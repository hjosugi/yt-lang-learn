"use strict"

// Only poll while someone is looking. Never replay an interrupted save or translation.
function ytllWatchServer(probe, report = () => {}) {
  const label = document.getElementById("server-state")
  const help = document.getElementById("server-help")
  const retry = document.getElementById("reconnect")
  let pending = false
  let timer
  async function check() {
    if (pending) return
    pending = retry.disabled = true
    if (!help.hidden) retry.textContent = "確認中…"
    clearTimeout(timer)
    let result
    try {
      result = await probe()
    } catch {
      // An unavailable server and an unreachable one cannot be distinguished here.
    }
    const connected = result?.app === "ytll"
    if (help.hidden !== connected || !label.dataset.state) {
      label.dataset.state = connected ? "up" : "down"
      label.textContent = connected ? "サーバー稼働中" : "サーバー未接続"
      help.hidden = connected
    }
    label.title = connected ? "このPCの ytll " + result.version : "このPCの ytll から応答がありません"
    pending = retry.disabled = false
    retry.textContent = "接続を再確認"
    if (!document.hidden) timer = setTimeout(check, connected ? 10000 : 3000)
    report(connected ? result : null)
  }
  retry.onclick = async () => {
    if (pending) return
    await check()
    if (!help.hidden) help.querySelector("details").open = true
  }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(timer)
    else check()
  })
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) check()
  })
  check()
  return check
}
