// Edit src/extension/menu.ts, then run npm run build.
"use strict";
function $(id) {
    return document.getElementById(id);
}
let tab;
let state;
let settings;
let savedRevision = 0;
let capturing = false;
let apiAvailable = false;
let defaultProvider = "local";
let override;
let serverReady = false;
let busy = false;
function say(message, error = false) {
    // A live region that is rewritten with the same words is read out again.
    if ($("result").textContent !== message)
        $("result").textContent = message;
    $("result").hidden = !message;
    $("result").classList.toggle("error", error);
}
function show() {
    $("on").checked = settings.on && !settings.folded;
    $("placement").value = settings.placement;
    $("count").value = settings.count === 1 ? "1" : settings.count + "-" + settings.advance;
    $("auto-size").checked = !settings.fontSize;
    if (document.activeElement !== $("font-size"))
        $("font-size").value = String(ytllFontSize(settings, state?.playerHeight));
    const list = state?.belowOnly && settings.list === "inside" ? "left" : settings.list;
    for (const button of document.querySelectorAll("[data-list]")) {
        button.hidden = Boolean(state?.belowOnly && button.dataset.list === "inside");
        button.setAttribute("aria-pressed", String(button.dataset.list === list && !settings.listFolded));
    }
}
async function save(values) {
    settings = await ytllSave(values);
    show();
}
$("on").onchange = () => save({ on: $("on").checked, folded: false });
$("placement").onchange = () => save({ placement: $("placement").value });
$("count").onchange = () => {
    const [count, advance = settings.advance] = $("count").value.split("-");
    save({ count: Number(count), advance });
};
$("auto-size").onchange = () => save({ fontSize: $("auto-size").checked ? 0 : Number($("font-size").value), size: 100 });
$("font-size").onchange = () => {
    if ($("font-size").reportValidity())
        save({ fontSize: $("font-size").valueAsNumber });
    else
        $("font-size").value = String(ytllFontSize(settings, state?.playerHeight));
};
// Return to the live plan view without leaving old balances in duplicate tabs.
$("usage").onclick = async (event) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)
        return;
    event.preventDefault();
    const url = $("usage").href;
    const tabs = await chrome.tabs.query({ currentWindow: true, url: "http://127.0.0.1/*" });
    const open = tabs.find((item) => item.url === url);
    if (!open)
        return chrome.tabs.create({ url });
    if (open.id === undefined)
        return;
    await chrome.tabs.reload(open.id);
    await chrome.tabs.update(open.id, { active: true });
};
for (const button of document.querySelectorAll("[data-page]")) {
    button.onclick = () => chrome.tabs.create({ url: `popup.html?tab=${tab.id}#${button.dataset.page}` });
}
for (const button of document.querySelectorAll("[data-list]")) {
    button.onclick = () => {
        chrome.sidePanel.close?.({ tabId: tab.id }).catch(() => { });
        save({ list: button.getAttribute("aria-pressed") === "true" ? "none" : button.dataset.list ?? "none", listFolded: false });
    };
}
$("open-side").onclick = async () => {
    try {
        if ($("open-side").getAttribute("aria-pressed") === "true" && chrome.sidePanel.close) {
            await chrome.sidePanel.close({ tabId: tab.id });
            return refresh();
        }
        await chrome.sidePanel.open({ tabId: tab.id });
        await save({ list: "none" });
        window.close();
    }
    catch (error) {
        say(ytllErrorText(error), true);
    }
};
$("open-tab").onclick = async () => {
    chrome.sidePanel.close?.({ tabId: tab.id }).catch(() => { });
    await save({ list: "none" });
    const open = await panelTab();
    if (open)
        await chrome.tabs.update(open.tabId, { active: true });
    else
        await chrome.tabs.create({ url: `panel.html?tab=${tab.id}` });
};
const worker = (type, values) => chrome.runtime.sendMessage({ to: "worker", type, tabId: tab.id, ...values });
$("recognition").ontoggle = () => {
    if (!$("recognition").open || !state?.videoId)
        return;
    if (!$("result").classList.contains("error"))
        say("");
    const request = async (path, patch) => {
        try {
            return await ytllApi(path, patch);
        }
        catch (error) {
            checkConnection?.();
            throw error;
        }
    };
    YtllRecognition.edit($("recognition-edit"), state.videoId, request, (video, result) => {
        savedRevision = video.rev ?? 0;
        $("current-recognition").textContent = YtllRecognition.summary(video);
        $("recognition").open = false;
        $("recognition-edit").replaceChildren();
        $("recognition").querySelector("summary")?.focus();
        say(result);
    });
};
async function panelTab() {
    const url = chrome.runtime.getURL(`panel.html?tab=${tab.id}`);
    const tabs = await chrome.runtime.getContexts({ contextTypes: ["TAB"], documentUrls: [url] });
    return tabs[0];
}
async function refresh() {
    const [current, capture, panel, other, layout] = await Promise.all([
        chrome.tabs.sendMessage(tab.id, { to: "content", type: "state" }).catch(() => null),
        worker("capture-state"),
        chrome.runtime.getContexts({ contextTypes: ["SIDE_PANEL"], windowIds: [tab.windowId] }),
        panelTab(),
        chrome.sidePanel.getLayout?.().catch(() => null),
    ]);
    if (busy)
        return;
    if (state?.videoId !== current?.videoId || capturing !== Boolean(capture?.value)) {
        say("");
        failure = false;
        override = undefined;
    }
    if (state?.videoId !== current?.videoId) {
        savedRevision = 0;
        $("recognition").open = false;
        $("recognition-edit").replaceChildren();
    }
    state = current;
    $("recognition").hidden = !state?.hasVideo;
    // The tab polls independently and may still report the settings from before a save.
    if (!$("recognition").open && (state?.status?.rev ?? 0) >= savedRevision) {
        $("current-recognition").textContent = YtllRecognition.summary(state?.status);
    }
    capturing = Boolean(capture?.value);
    $("audio").hidden = !capturing && !ytllNeedsAudio(state);
    showApiChoice();
    $("locations").hidden = $("video-actions").hidden = !state?.hasVideo;
    $("open-side").setAttribute("aria-pressed", String(panel.length > 0));
    $("open-tab").textContent = other ? "別タブへ移動" : "別タブ";
    const side = layout?.side;
    const bothLeft = side === "left" && !state?.listBelow;
    document.querySelector('[data-list="left"]').textContent =
        state?.listBelow ? "動画の下" : bothLeft ? "左サイドバー（動画）" : "左サイドバー";
    $("open-side").textContent = side === "left" ? (bothLeft ? "左サイドバー（ブラウザ）" : "左サイドバー")
        : side === "right" ? "右サイドバー" : "ブラウザのサイドバー";
    const apiError = state?.status?.messages?.speech_api;
    if (capturing)
        $("recording").textContent = capture?.useApi && !apiError
            ? "OpenAI API で音声取り込み中" : "このPCで音声取り込み中";
    $("recording").classList.toggle("active", capturing);
    if (capturing)
        $("api-live").hidden = !capture?.useApi || Boolean(apiError);
    const problem = !state?.count && !capturing ? state?.status?.problem : "";
    const part = state?.status?.problemTab;
    // When capture is the way out, its button is the one to press.
    $("capture").className = capturing || (problem && part && serverReady) ? "btn btn-primary" : "btn btn-outline-secondary";
    $("retry").hidden = !(problem && state?.status?.problemRetry && serverReady);
    // The reason has its own place above; do not repeat it among the progress notes.
    const messages = [capture?.status, ...Object.values(state?.status?.messages ?? {})]
        .filter((text) => text && text !== problem);
    $("progress").hidden = !messages.length;
    $("status").textContent = messages.join("　");
    if (capturing && apiError)
        say(apiError, true);
    else if (capturing && capture?.problem && capture.status)
        say(capture.status, true);
    else if (state?.offline && $("server-help").hidden) {
        const notice = "動画の字幕は自動で再接続します。最大15秒ほどお待ちください。";
        if ($("result").hidden || $("result").classList.contains("error"))
            say(notice, true);
        else {
            $("progress").hidden = false;
            $("status").textContent = [notice, ...messages].join("　");
        }
    }
    // A failed press keeps its own explanation until the next one.
    else if (failure)
        return show();
    // The section about starting the server explains this one.
    else if (!serverReady)
        say("");
    else if (state?.status?.messages?.ai)
        say(state.status.messages.ai, true);
    // Without subtitles the reason belongs next to the start button, not in a closed section.
    else if (problem) {
        const lead = part?.match(/^(急ぐときは、|再生できる場合は、)/)?.[0] ?? "";
        const again = Date.now() - retriedAt < 30000 ? "もう一度試しましたが、" : "";
        say(again + (part && !$("audio").hidden
            ? problem.replace(part, lead) + `下の「${$("capture").textContent}」を押して、動画を再生してください。`
            : problem), true);
    }
    else if (!capturing && !state?.count && state?.status?.messages?.subs)
        say(state.status.messages.subs);
    else if (capturing && !state?.count && capture?.status)
        say(capture.status);
    else if (!state && tab.url?.startsWith("https://www.youtube.com/"))
        say("YouTube の動画ページを再読み込みしてください。");
    else if ($("result").classList.contains("error"))
        say("");
    show();
}
function showApiChoice() {
    if (busy)
        return;
    const disconnected = !serverReady || Boolean(state?.offline);
    const choose = !disconnected && apiAvailable && !capturing && !$("audio").hidden;
    $("audio-settings").hidden = capturing;
    $("api-setup").hidden = disconnected || apiAvailable || capturing || $("audio").hidden ||
        Boolean(state?.status?.problem);
    if ($("api-setup").hidden)
        $("api-setup").open = false;
    $("use-api").hidden = !choose;
    $("capture").disabled = !capturing && disconnected;
    $("api-choice").disabled = !choose;
    $("api-choice").value = choose ? override ?? defaultProvider : "local";
    $("recording").hidden = choose;
    if (capturing) {
        $("capture").textContent = "取り込みを停止";
        return;
    }
    const remote = $("api-choice").value === "openai";
    $("capture").textContent = remote ? "OpenAI に送信して開始" : "このPCで開始";
    $("api-live").hidden = !remote;
    $("recording").textContent = !serverReady ? "サーバー未接続のため開始できません"
        : state?.offline ? "字幕を再接続中…" : "このPCで認識";
}
$("api-choice").onchange = () => {
    override = $("api-choice").value === "openai" ? "openai" : "local";
    showApiChoice();
};
let failure = false;
let checkConnection;
let retriedAt = 0;
$("retry").onclick = async () => {
    const id = state?.videoId;
    if (!id)
        return;
    $("retry").disabled = true;
    failure = false;
    try {
        await ytllApi(`/api/videos/${id}/refresh`, {});
        retriedAt = Date.now();
        say("字幕をもう一度確認しています。");
    }
    catch (error) {
        failure = true;
        say(ytllErrorText(error), true);
    }
    finally {
        $("retry").disabled = false;
    }
};
$("capture").onclick = async () => {
    failure = false;
    say("");
    busy = true;
    $("capture").disabled = $("api-choice").disabled = true;
    const stopping = capturing;
    let starting = !capturing;
    let useApi = false;
    try {
        const videoId = state?.videoId ?? "";
        if (!capturing && !videoId)
            return;
        useApi = !$("use-api").hidden && $("api-choice").value === "openai";
        $("capture").textContent = capturing ? "停止中…" : useApi ? "OpenAI への送信を準備中…" : "準備中…";
        const streamId = capturing ? "" : await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id });
        starting = false;
        // Captions made now are meant to be seen.
        if (!stopping && (!settings.on || settings.folded))
            await save({ on: true, folded: false });
        const result = capturing ? await worker("capture-stop") : await worker("capture-start", {
            streamId, videoId, useApi,
        });
        if (result.error)
            throw new Error(result.error);
        say("");
    }
    catch (error) {
        failure = true;
        override = "local";
        // Only a paid service makes "nothing was sent" worth saying.
        say(starting ? "取り込みを開始できませんでした。" + (useApi ? "音声は送信していません。" : "") + ytllErrorText(error)
            : ytllErrorText(error), true);
    }
    finally {
        busy = false;
        await refresh();
        if (stopping && !failure && !capturing)
            say("音声の取り込みを停止しました。");
    }
};
(async () => {
    const [active] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!active || active.id === undefined)
        return;
    tab = { ...active, id: active.id };
    settings = ytllSettings((await chrome.storage.local.get("settings")).settings);
    YtllTheme.set(settings.theme);
    show();
    await refresh();
    setInterval(refresh, 2000);
    worker("sync").catch(() => { });
    checkConnection = ytllWatchServer(() => ytllApi("/api/ping"), (result) => {
        $("method").hidden = $("translation").hidden = !result;
        serverReady = Boolean(result);
        apiAvailable = Boolean(result?.speech_api);
        defaultProvider = result?.settings.capture_provider === "openai" ? "openai" : "local";
        showApiChoice();
        if (!result)
            return;
        $("api-price").textContent = `音声1時間あたり約${result.speech_hour_usd}米ドル。`;
        const { settings: server, translation_check: last, ai: available } = result;
        YtllTheme.set(server.theme);
        const names = { claude: "Claude Code", codex: "Codex", hermes: "Hermes", muse: "Muse Code", local: "端末内翻訳", auto: "自動切り替え" };
        const date = last && new Date(last.at * 1000).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "numeric", minute: "2-digit" });
        const unsupported = server.ai === "local" && state?.status?.lang && (state.status.lang.split("-")[0] !== "en" || state.status.target !== "ja");
        $("method").textContent = server.ai === "off" ? "新しい字幕の翻訳はオフ"
            : unsupported ? "端末内翻訳はこの動画に未対応"
                : !available.length ? names[server.ai] + (server.ai === "local" ? "　モデルが必要です" : "　利用できません。設定を確認してください")
                    : names[server.ai] + "　" + (last ? (server.ai === "auto" ? names[last.provider] + " " : "") + date + " 試訳成功" : "試訳は未確認");
    });
})();
