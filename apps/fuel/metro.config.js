const { getDefaultConfig } = require("expo/metro-config");
const path = require("node:path");
const config = getDefaultConfig(__dirname);
const web = path.resolve(
  __dirname,
  "../../packages/kor-travel-transport-admin/frontend",
);
config.watchFolders.push(
  path.join(web, "lib"),
  path.join(web, "public/fuel-brands"),
);
config.resolver.nodeModulesPaths = [path.join(__dirname, "node_modules")];
config.resolver.resolveRequest = (context, name, platform) =>
  context.resolveRequest(
    context,
    name.replace(/^@(?:web)?\//, web + "/"),
    platform,
  );
module.exports = config;
