import react from "@vitejs/plugin-react";

export default {
  plugins: [react()],
  define: {
    "process.env.NODE_ENV": JSON.stringify("production"),
  },
  build: {
    lib: {
      entry: "src/index.js",
      name: "TrameLlmReact",
      formats: ["umd"],
      fileName: () => "trame-llm-react.umd.js",
      cssFileName: "trame-llm-react",
    },
    outDir: "../src/trame_llm/module/serve/react",
    rollupOptions: {
      external: ["react", "react-dom"],
      output: {
        globals: {
          react: "React",
          "react-dom": "ReactDOM",
        },
      },
    },
  },
};
