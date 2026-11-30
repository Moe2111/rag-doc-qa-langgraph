import { defineConfig } from "vitest/config";

// Only the pure modules in lib/ are unit-tested; components are checked in the browser.
export default defineConfig({
  test: {
    include: ["lib/**/*.test.ts"],
    environment: "node",
  },
});
