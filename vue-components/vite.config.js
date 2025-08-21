export default {
  base: "./",
  build: {
    lib: {
      entry: "./src/main.js",
      name: "trame_llm",
      formats: ["umd"],
      fileName: "trame_llm",
    },
    rollupOptions: {
      external: ["vue"],
      output: {
        globals: {
          vue: "Vue",
        },
      },
    },
    outDir: "../src/trame_llm/module/serve",
    assetsDir: ".",
  },
};
