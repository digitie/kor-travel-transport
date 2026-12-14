// 로그아웃 알림은 화면 폐기용이다. 권한은 항상 BFF에서 다시 확인한다.
const channelName = "kor-travel-transport:admin-logout";

const invalidations = new EventTarget();

export function discardAdminView() {
  invalidations.dispatchEvent(new Event("discard"));
}

export function notifyAdminLogout() {
  discardAdminView();
  try {
    const channel = new BroadcastChannel(channelName);
    channel.postMessage("logout");
    channel.close();
  } catch {
    // 메시지 채널이 없는 브라우저도 POST 로그아웃을 그대로 진행한다.
    try {
      localStorage.setItem(channelName, "logout");
      localStorage.removeItem(channelName);
    } catch { /* 저장소가 차단된 경우 탭 복귀 시 재확인한다. */ }
  }
}

export function onAdminLogout(discard: () => void) {
  invalidations.addEventListener("discard", discard);
  const unsubscribe = onRemoteLogout(discard);
  return () => {
    invalidations.removeEventListener("discard", discard);
    unsubscribe();
  };
}

function onRemoteLogout(discard: () => void) {
  try {
    const channel = new BroadcastChannel(channelName);
    channel.onmessage = event => { if (event.data === "logout") discard(); };
    return () => channel.close();
  } catch {
    function receive(event: StorageEvent) {
      if (event.key === channelName && event.newValue === "logout") discard();
    }
    window.addEventListener("storage", receive);
    return () => window.removeEventListener("storage", receive);
  }
}
