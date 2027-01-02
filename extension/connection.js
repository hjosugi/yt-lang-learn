// Edit src/extension/connection.ts, then run npm run build.
"use strict";
function ytllWatchServer(probe, report = () => { }) {
    const label = document.querySelector("#server-state");
    const help = document.querySelector("#server-help");
    const retry = document.querySelector("#reconnect");
    let pending = false;
    let timer;
    async function check() {
        if (pending)
            return;
        pending = retry.disabled = true;
        if (!help.hidden)
            retry.textContent = "確認中…";
        clearTimeout(timer);
        let result = null;
        try {
            result = await probe();
        }
        catch {
            // An unavailable server and an unreachable one cannot be distinguished here.
        }
        const connected = result?.app === "ytll";
        if (help.hidden !== connected || !label.dataset.state) {
            label.dataset.state = connected ? "up" : "down";
            label.textContent = connected ? "サーバー稼働中" : "サーバー未接続";
            help.hidden = connected;
            // With the server down, how to start it is the only thing worth reading.
            if (!connected)
                help.querySelector("details").open = true;
        }
        label.title = connected && result ? "このPCの ytll " + result.version : "このPCの ytll から応答がありません";
        pending = retry.disabled = false;
        retry.textContent = "接続を再確認";
        if (!document.hidden)
            timer = setTimeout(check, connected ? 10000 : 3000);
        report(connected ? result : null);
    }
    retry.onclick = async () => {
        if (pending)
            return;
        await check();
        if (help.hidden)
            return;
        help.querySelector("details").open = true;
        retry.textContent = "まだ接続できません";
    };
    document.addEventListener("visibilitychange", () => {
        if (document.hidden)
            clearTimeout(timer);
        else
            check();
    });
    window.addEventListener("pageshow", (event) => {
        if (event.persisted)
            check();
    });
    check();
    return check;
}
