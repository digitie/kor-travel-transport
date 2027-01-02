const { withMainActivity } = require("expo/config-plugins");

const CLASS = "class MainActivity : ReactActivity() {\n";
const CODE = `  // 앱이 정리된 뒤 링크를 누르면 Android는 전에 앱을 켠 주소로 화면을 만들고 누른 링크는 따로 준다.
  override fun onNewIntent(intent: android.content.Intent) {
    setIntent(intent)
    super.onNewIntent(intent)
  }

`;

/** 앱이 다시 시작하는 사이 받은 링크를 앱이 읽는 첫 주소로 넘긴다. */
module.exports = (config) =>
  withMainActivity(config, (activity) => {
    const { contents } = activity.modResults;
    if (contents.includes(CODE)) return activity;
    if (!contents.includes(CLASS))
      throw new Error("MainActivity의 모양이 바뀌었습니다.");
    activity.modResults.contents = contents.replace(CLASS, () => CLASS + CODE);
    return activity;
  });
