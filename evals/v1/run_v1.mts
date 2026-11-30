// v1 baseline runner. SPENDS CREDIT (Voyage, Anthropic, Pinecone writes).
//
// Drives v1's own lib/ functions, unchanged, from a checkout of
// rag-doc-qa@8db1204, so v1 itself stays read-only. Started by
// `uv run python -m evals.v1 ingest|ask --v1-dir <checkout>`, which runs it in the
// checkout with ANTHROPIC_API_KEY and VOYAGE_API_KEY from v2's Settings:
//
//   ingest          the 3 PDFs -> PINECONE_INDEX
//   ask [ids...]    golden set -> evals/results/v1-<UTC>.jsonl (first line: a header)
//
// PINECONE_API_KEY and PINECONE_INDEX come from the checkout's .env.local. The index
// name must contain "eval", so the live demo's index is never written or read.
// S3 is skipped: v1's answers never read it. v1 has no conversation memory, so
// follow-ups are asked on their own, as v1 users would have had to.

import { execFileSync } from "node:child_process";
import { createRequire } from "node:module";
import { readFileSync, readdirSync, appendFileSync, mkdirSync } from "node:fs";
import path from "node:path";
import { pathToFileURL, fileURLToPath } from "node:url";

const V2_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const V1_DIR = process.cwd();
const TOP_K = 4; // v1's app/api/query/route.ts

type Golden = { id: string; question: string; documents: string[] | null };

async function v1<T>(module: string): Promise<T> {
    return (await import(pathToFileURL(path.join(V1_DIR, "lib", module)).href)) as T;
}

const requireV1 = createRequire(path.join(V1_DIR, "package.json"));

function loadEnv(): void {
    const dotenv = requireV1("dotenv") as { config: (o: { path: string; quiet?: boolean }) => unknown };
    dotenv.config({ path: path.join(V1_DIR, ".env.local"), quiet: true });
    for (const name of ["PINECONE_API_KEY", "PINECONE_INDEX", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"]) {
        if (!process.env[name]) throw new Error(`${name} is not set`);
    }
    if (!process.env.PINECONE_INDEX!.includes("eval")) {
        throw new Error(`PINECONE_INDEX "${process.env.PINECONE_INDEX}" is not an eval index`);
    }
}

async function header(runId: string): Promise<Record<string, unknown>> {
    const git = (...args: string[]) => execFileSync("git", args, { cwd: V1_DIR, encoding: "utf-8" }).trim();
    const { Pinecone } = requireV1("@pinecone-database/pinecone") as {
        Pinecone: new (o: { apiKey: string }) => {
            index: (n: string) => { describeIndexStats: () => Promise<{ totalRecordCount?: number }> };
        };
    };
    const index = process.env.PINECONE_INDEX!;
    const stats = await new Pinecone({ apiKey: process.env.PINECONE_API_KEY! }).index(index).describeIndexStats();
    return {
        run_id: runId,
        v1_commit: git("rev-parse", "HEAD") + (git("status", "--porcelain", "--untracked-files=no") ? "+dirty" : ""),
        pinecone_index: index,
        index_vectors: stats.totalRecordCount ?? null,
        top_k: TOP_K,
    };
}

async function ingest(): Promise<void> {
    const { extractText } = await v1<{ extractText: (f: File) => Promise<string> }>("extract.ts");
    const { chunkText } = await v1<{ chunkText: (t: string) => string[] }>("chunk.ts");
    const { embedBatch } = await v1<{ embedBatch: (t: string[]) => Promise<number[][]> }>("embeddings.ts");
    const { upsertVectors } = await v1<{
        upsertVectors: (r: { id: string; values: number[]; metadata?: Record<string, string> }[]) => Promise<void>;
    }>("pinecone.ts");

    const corpus = path.join(V2_ROOT, "evals", "corpus");
    for (const name of readdirSync(corpus).filter((n) => n.endsWith(".pdf")).sort()) {
        const file = new File([readFileSync(path.join(corpus, name))], name, { type: "application/pdf" });
        const chunks = chunkText(await extractText(file));
        const vectors = await embedBatch(chunks);
        // Same ids and metadata as v1's ingest route, minus the S3 key.
        await upsertVectors(
            chunks.map((chunk, i) => ({ id: `${name} ${i}`, values: vectors[i], metadata: { source: name, text: chunk } })),
        );
        console.log(`${name}: ${chunks.length} chunks`);
    }
}

async function ask(ids: string[]): Promise<void> {
    const { embed } = await v1<{ embed: (t: string) => Promise<number[]> }>("embeddings.ts");
    const { searchSimilar } = await v1<{
        searchSimilar: (v: number[], k?: number, s?: string[]) => Promise<{ metadata?: Record<string, unknown> }[]>;
    }>("pinecone.ts");
    const { answerQuestion } = await v1<{
        answerQuestion: (q: string, c: { text: string; source: string }[]) => Promise<string>;
    }>("anthropic.ts");

    const golden = readFileSync(path.join(V2_ROOT, "evals", "golden.jsonl"), "utf-8")
        .split("\n")
        .filter((l) => l.trim())
        .map((l) => JSON.parse(l) as Golden);
    const unknown = ids.filter((id) => !golden.some((g) => g.id === id));
    if (unknown.length) throw new Error(`unknown golden ids: ${unknown.join(", ")}`);
    const items = ids.length ? golden.filter((g) => ids.includes(g.id)) : golden;

    const runId = new Date().toISOString().replace(/[-:]/g, "").replace(/\.\d+Z$/, "Z");
    const dir = path.join(V2_ROOT, "evals", "results");
    mkdirSync(dir, { recursive: true });
    const out = path.join(dir, `v1-${runId}.jsonl`);
    appendFileSync(out, JSON.stringify({ header: await header(runId) }) + "\n", "utf-8");

    for (const item of items) {
        const started = performance.now();
        let record: Record<string, unknown>;
        try {
            // Same steps as v1's app/api/query/route.ts.
            const matches = await searchSimilar(await embed(item.question), TOP_K, item.documents ?? undefined);
            const chunks = matches.map((m) => ({
                text: String(m.metadata?.text ?? ""),
                source: String(m.metadata?.source ?? "unknown"),
            }));
            const answer = await answerQuestion(item.question, chunks);
            record = { id: item.id, answer, retrieved: chunks, seconds: (performance.now() - started) / 1000 };
        } catch (error) {
            record = { id: item.id, error: String(error).slice(0, 300), seconds: 0 };
        }
        appendFileSync(out, JSON.stringify(record) + "\n", "utf-8");
        console.log(`${item.id.padEnd(32)} ${record.error ?? "done"} ${(record.seconds as number).toFixed(1)}s`);
    }
    console.log(`wrote ${path.relative(V2_ROOT, out)}`);
}

loadEnv();
const [command, ...rest] = process.argv.slice(2);
if (command === "ingest") await ingest();
else if (command === "ask") await ask(rest);
else throw new Error("usage: run_v1.mts ingest | ask [ids...]");
