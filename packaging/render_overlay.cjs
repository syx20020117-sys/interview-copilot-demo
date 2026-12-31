// Optional build step. Install @resvg/resvg-js@2.6.2 locally or on NODE_PATH,
// then run node packaging/render_overlay.cjs. The desktop app only loads PNGs.
const fs = require("node:fs");
const path = require("node:path");
const { Resvg } = require("@resvg/resvg-js");

const source = fs.readFileSync(path.join(__dirname, "overlay.svg"));
const output = path.join(__dirname, "..", "InterviewCopilot", "interview_copilot", "static");

for (const percent of [100, 125, 150, 175, 200, 225, 250, 300]) {
  const image = new Resvg(source, {
    fitTo: { mode: "width", value: 2 * percent },
    font: { loadSystemFonts: false },
  }).render();
  if (image.width !== 2 * percent || image.height !== percent) {
    throw new Error(`Unexpected overlay sheet dimensions at ${percent}%`);
  }
  const name = percent === 100 ? "overlay.png" : `overlay-${percent}.png`;
  fs.writeFileSync(path.join(output, name), image.asPng());
}
