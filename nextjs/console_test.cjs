// Shows what console breadcrumbs carry, with and without the Console integration.
//
// usage: node console_test.cjs default|no_console
//   default     SDK defaults
//   no_console  Console integration removed (recommended)
//
// With no SENTRY_DSN set, events are captured in memory and nothing is sent.
const Sentry = require("@sentry/nextjs");
const { createTransport } = require("@sentry/core");

const mode = process.argv[2] || "default";
const sent = [];
const memoryTransport = (opts) =>
  createTransport(opts, async (req) => {
    sent.push(req.body.toString());
    return { statusCode: 200 };
  });

const options = {
  dsn: process.env.SENTRY_DSN || "https://public@o0.ingest.sentry.io/0",
  environment: "dev",
  release: `console-test@${mode}`,
  tracesSampleRate: 0,
};
if (!process.env.SENTRY_DSN) options.transport = memoryTransport;
if (mode === "no_console") {
  // The recommended change: drop console breadcrumbs.
  options.integrations = (defaults) => defaults.filter((i) => i.name !== "Console");
}
Sentry.init(options);

// Fake conversation object, built at runtime so it never appears in
// stack-frame source context.
const tag = (k) => ["PII", k].join("-"); // assembled so the marker never appears in source context
const conversation = process.env.FAKE_CONVO
  ? JSON.parse(process.env.FAKE_CONVO)
  : { transcript: `${tag("TX-CONSOLE")} hi`, caller: tag("NAME-JS") };
console.log("conversation loaded", conversation);

Sentry.setTag("variant", mode);
Sentry.captureException(new Error(`dashboard failure (${mode})`));
Sentry.flush(2000).then(() => {
  if (process.env.SENTRY_DSN) return;
  const all = sent.join("\n");
  const types = [...all.matchAll(/"type":"(event|log)"/g)].map((m) => m[1]);
  process.stderr.write(
    `${mode}: items=${JSON.stringify(types)} ` +
      `console breadcrumb=${all.includes('"category":"console"')} ` +
      `fake PII in payload=${all.includes("PII-TX-CONSOLE")}\n`
  );
});
