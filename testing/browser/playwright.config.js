const { defineConfig } = require("@playwright/test");
const path = require("node:path");

const reports = process.env.REPORT_DIR || "/reports";
module.exports = defineConfig({
  testMatch: "catalog.spec.js",
  timeout: 45000,
  expect: { timeout: 10000 },
  use: {
    baseURL: process.env.FRONTEND_URL || "http://frontend:8080",
    locale: "ru-RU",
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
  },
  outputDir: path.join(reports, "diagnostics"),
  reporter: [["list"], ["junit", { outputFile: path.join(reports, "junit.xml") }]],
});
