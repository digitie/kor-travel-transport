const { withProjectBuildGradle } = require("expo/config-plugins");

/**
 * 공용 로그인 모듈이 쓰는 googleid 1.2.1은 Kotlin 2.4로 만들어져 이 Expo의 Kotlin 2.2로 읽을 수 없다.
 * Expo의 Kotlin이 올라가거나 공용 모듈이 버전을 맞추면 이 파일을 지운다.
 */
module.exports = (config) =>
  withProjectBuildGradle(config, (project) => {
    const force = `allprojects {
  configurations.configureEach {
    resolutionStrategy.force "com.google.android.libraries.identity.googleid:googleid:1.1.1"
  }
}
`;
    if (!project.modResults.contents.includes(force))
      project.modResults.contents += "\n" + force;
    return project;
  });
