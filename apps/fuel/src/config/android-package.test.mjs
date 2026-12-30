import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { checkAndroidPackage } from "../../scripts/check-android-package.mjs";

const config = readFileSync(new URL("../../app.json", import.meta.url), "utf8");
const id = "org.digitie.fuel";

test("Fuel Android 식별자를 바꿔도 웹의 네 경로와 앱 스킴을 유지한다", () => {
  const { expo } = JSON.parse(config);
  assert.equal(expo.android.package, id);
  assert.equal(expo.scheme, "digitie-fuel");
  assert.deepEqual(expo.android.intentFilters, [{
    action: "VIEW",
    autoVerify: true,
    category: ["BROWSABLE", "DEFAULT"],
    data: ["/", "/statistics", "/public/fuel", "/public/fuel/statistics"].map((path) => ({
      scheme: "https", host: "fuel.digitie.mywire.org", path,
    })),
  }]);
});

function nativeFiles() {
  return {
    "app.json": config,
    "android/app/build.gradle": `namespace "${id}"\n  applicationId "${id}"`,
    "android/app/src/main/java/org/digitie/fuel/MainActivity.kt": `package ${id}\n`,
    "android/app/src/main/java/org/digitie/fuel/MainApplication.kt": `package ${id}\n`,
  };
}

test("Gradle과 두 Kotlin 진입점이 Expo 패키지와 모두 같아야 한다", () => {
  const files = nativeFiles();
  assert.equal(checkAndroidPackage((path) => files[path]), id);
  for (const path of Object.keys(files).filter((path) => path.endsWith(".kt"))) {
    const stale = { ...files, [path]: "package fuel.digitie.org" };
    assert.throws(() => checkAndroidPackage((name) => stale[name]), /패키지 선언/);
  }
});

test("이전 prebuild의 applicationId나 namespace가 하나만 남아도 릴리스를 중단한다", () => {
  for (const key of ["applicationId", "namespace"]) {
    const files = nativeFiles();
    const gradle = "android/app/build.gradle";
    files[gradle] = files[gradle].replace(`${key} "${id}"`, `${key} "fuel.digitie.org"`);
    assert.throws(() => checkAndroidPackage((path) => files[path]), new RegExp(key));
  }
});
