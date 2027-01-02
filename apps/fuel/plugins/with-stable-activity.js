const { AndroidConfig, withAndroidManifest } = require("expo/config-plugins");

const CHANGES = ["fontScale", "density", "locale", "layoutDirection"];

/** 글자 크기, 화면 크기, 언어를 바꿔도 Android가 화면을 새로 만들지 않고 앱에 알리기만 하게 한다. */
module.exports = (config) =>
  withAndroidManifest(config, (manifest) => {
    const activity = AndroidConfig.Manifest.getMainActivityOrThrow(manifest.modResults);
    const now = activity.$["android:configChanges"]?.split("|") ?? [];
    activity.$["android:configChanges"] = [...new Set([...now, ...CHANGES])].join("|");
    return manifest;
  });
