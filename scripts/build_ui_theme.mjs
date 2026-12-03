import { mkdir, readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { createHash } from "node:crypto";
import * as sass from "sass";

const root = fileURLToPath(new URL("../", import.meta.url));
const vendor = path.join(root, "frontend/journey/vendor");
const source = path.join(root, "frontend/theme/ssu-minty.scss");
const versions = {};
for (const name of ["bootstrap", "bootswatch"]) {
  const pkg = JSON.parse(
    await readFile(
      path.join(root, "node_modules", name, "package.json"),
      "utf8",
    ),
  );
  if (pkg.version !== "5.3.8")
    throw new Error(`Use locked ${name} 5.3.8 before building.`);
  versions[name] = pkg.version;
}
const result = sass.compile(source, {
  loadPaths: [path.join(root, "node_modules")],
  style: "compressed",
  sourceMap: false,
  // Bootstrap 5.3 uses the legacy Sass API internally. Keep this scoped to the
  // build, not the browser/tests; migration is an upstream major-version task.
  quietDeps: true,
  silenceDeprecations: ["import"],
});
if (/@import\b|url\(\s*['"]?https?:/i.test(result.css))
  throw new Error(
    "Theme must be self-contained, with no external fonts/imports.",
  );
await mkdir(vendor, { recursive: true });
const header =
  "/*! Bootstrap 5.3.8 (Bootstrap Authors) + Bootswatch Minty 5.3.8 (Thomas Park). MIT; see vendor licenses. SSU-Time selective/customized build. */\n";
const css = header + result.css + "\n";
await writeFile(path.join(vendor, "ssu-minty.min.css"), css);
for (const name of ["bootstrap", "bootswatch"]) {
  await writeFile(
    path.join(vendor, `${name}-LICENSE.txt`),
    await readFile(path.join(root, "node_modules", name, "LICENSE")),
  );
}
console.log(
  JSON.stringify(
    {
      file: "frontend/journey/vendor/ssu-minty.min.css",
      ...versions,
      bytes: Buffer.byteLength(css),
      sha256: createHash("sha256").update(css).digest("hex"),
    },
    null,
    2,
  ),
);
