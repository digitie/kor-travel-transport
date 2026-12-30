import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));

// 이전 prebuild의 Android 소스가 남았으면 서명 전에 중단한다.
export function checkAndroidPackage(read) {
  const id = JSON.parse(read("app.json")).expo.android.package;
  if (id !== "fuel.digitie.org") {
    throw new Error("Fuel Android 패키지가 릴리스 대상과 다릅니다.");
  }
  const gradle = read("android/app/build.gradle");
  for (const key of ["applicationId", "namespace"]) {
    const pattern = new RegExp(`^\\s*${key}\\s*(?:=\\s*)?["']([^"']+)["']`, "gm");
    const declarations = [...gradle.matchAll(pattern)];
    if (declarations.length !== 1 || declarations[0][1] !== id) {
      throw new Error(`Android ${key}와 Expo 패키지가 다릅니다.`);
    }
  }
  for (const entry of ["MainActivity", "MainApplication"]) {
    const source = read(`android/app/src/main/java/${id.replaceAll(".", "/")}/${entry}.kt`);
    if (/^package\s+([\w.]+)/m.exec(source)?.[1] !== id) {
      throw new Error(`${entry}의 패키지 선언이 다릅니다.`);
    }
  }
  return id;
}

if (import.meta.main) {
  console.log(checkAndroidPackage((path) => readFileSync(resolve(root, path), "utf8")));
}
