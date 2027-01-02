// Edit src/extension/popup.ts, then run npm run build.
function $(id) {
    return document.getElementById(id);
}
const PAGE = "http://127.0.0.1:4820/#";
const form = $("form");
const UNITS = { linger: "秒", captionWidth: "%", listWidth: "px", bottom: "%", x: "%", boxOpacity: "%" };
const LOOK = [
    "font", "weight", "size", "fontSize", "placement", "captionWidth", "sourceColor", "targetColor", "boxColor", "boxOpacity",
    "highlight", "highlightColor", "bottom", "x",
];
// Shown until the video has subtitles of its own.
const SAMPLE = {
    text: "Did you see that? It lagged.",
    tr: "今の見た？ ラグったよ。",
    words: [
        [0, 1, 0, 3],
        [1, 2, 4, 7],
        [2, 3, 8, 11],
        [3, 4, 12, 17],
    ],
    speaker: 1,
    turn: true,
};
let settings = ytllSettings();
let server = null;
let tab = null;
let state = null;
let sample = [];
let sampleId;
let shownProblem = "";
function report(error) {
    say(ytllErrorText(error), true);
}
function say(text, alert = false) {
    if ($("status").textContent !== text)
        $("status").textContent = text;
    $("status").classList.toggle("alert-text", alert);
}
// ---- the preview ----------------------------------------------------------------------------
const stage = $("preview").attachShadow({ mode: "open" });
const css = document.createElement("style");
css.textContent = YtllCaption.CSS;
const frame = document.createElement("div");
frame.style.display = "contents";
const captions = document.createElement("div");
captions.className = "captions paused";
frame.append(captions);
stage.append(css, frame);
function preview() {
    const names = { 1: "話者 1", ...state?.status?.speakers };
    YtllCaption.dress(captions, settings);
    const px = ytllFontSize(settings, state?.playerHeight);
    captions.style.fontSize = px + "px";
    const fixed = settings.placement === "below";
    $("preview").style.backgroundColor = fixed ? settings.boxColor : "";
    $("preview").style.backgroundImage = !fixed && state?.videoId
        ? `url("https://i.ytimg.com/vi/${state.videoId}/mqdefault.jpg")` : "";
    const examples = sample.length ? sample : [
        SAMPLE, { text: "Wait, what happened?", tr: "待って、どうしたの？" },
        { text: "My screen froze.", tr: "画面が固まった。", turn: true, speaker: 1 },
    ];
    const items = examples.slice(0, settings.count);
    const current = settings.advance === "line" ? items.length - 1 : 0;
    captions.replaceChildren(...items.map((cue, i) => {
        const { node, clock } = YtllCaption.build(cue, settings, { names, past: i < current });
        if (i === current) {
            if (cue.words?.length)
                clock?.(cue.words[Math.floor(cue.words.length / 2)][0]);
            if (settings.count > 1 && settings.advance === "page")
                node.setAttribute("aria-current", "true");
        }
        return node;
    }));
    $("preview-note").textContent = `${sample.length ? "動画の字幕" : "見本"}　${px}px　${fixed ? "動画の下に固定" : "動画に重ねる"}`;
    const pairs = [
        ["原文", settings.source && settings.sourceColor],
        ["訳", settings.target && settings.targetColor],
    ];
    const weak = pairs.filter(([, color]) => color && YtllCaption.contrast(color, settings.boxColor) < 4.5);
    $("contrast").hidden = !weak.length;
    $("contrast").textContent = weak.length
        ? `${weak.map(([name]) => name).join("と")}の色が背景に近く、読みにくい組み合わせです。`
        : "";
}
// ---- settings kept by the browser -------------------------------------------------------------
function isField(element) {
    return element instanceof HTMLInputElement || element instanceof HTMLSelectElement;
}
function isSetting(name) {
    return Object.hasOwn(YTLL_DEFAULTS, name);
}
function input(name) {
    return form.querySelector(`input[name="${name}"]`);
}
function show() {
    for (const field of form.elements) {
        if (!isField(field) || !isSetting(field.name) || "server" in field.dataset)
            continue;
        const value = settings[field.name];
        if (field instanceof HTMLInputElement && field.type === "checkbox")
            field.checked = Boolean(value);
        else if (field instanceof HTMLInputElement && field.type === "radio")
            field.checked = field.value === String(value);
        else
            field.value = String(value);
    }
    input("on").checked = settings.on && !settings.folded;
    // One of the two lines always stays.
    input("source").disabled = settings.source && !settings.target;
    input("target").disabled = settings.target && !settings.source;
    $("advance").hidden = settings.count === 1;
    $("advance-note").textContent = settings.advance === "page"
        ? `${settings.count}つを同じ位置に表示し、今の字幕を枠で示します。`
        : `今の字幕を下に置き、${settings.count - 1}つ前まで残します。`;
    for (const [name, unit] of Object.entries(UNITS)) {
        const output = form.elements.namedItem(name + "-value");
        if (output instanceof HTMLOutputElement && isSetting(name))
            output.value = `${settings[name]}${unit}`;
    }
    $("offset").hidden = settings.placement === "below";
    input("boxOpacity").closest("label").hidden = settings.placement === "below";
    $("auto-size").checked = !settings.fontSize;
    $("pixels").value = String(ytllFontSize(settings, state?.playerHeight));
    input("hideTarget").closest("label").hidden = !(settings.source && settings.target);
    input("order").closest("fieldset").hidden = !(settings.source && settings.target);
    input("highlightColor").closest(".colors").hidden = settings.highlight === "none";
    preview();
}
async function change(values) {
    settings = { ...settings, ...values };
    show();
    await ytllSave(values);
}
form.addEventListener("input", (event) => {
    const field = event.target;
    if (!isField(field) || "server" in field.dataset || !isSetting(field.name))
        return;
    let value = field instanceof HTMLInputElement && field.type === "checkbox" ? field.checked : field.value;
    if (typeof YTLL_DEFAULTS[field.name] === "number")
        value = Number(value);
    change({ [field.name]: value, ...(field.name === "on" ? { folded: false } : {}) });
});
$("pixels").onchange = () => {
    if ($("pixels").reportValidity())
        change({ fontSize: $("pixels").valueAsNumber });
    else
        show();
};
$("auto-size").onchange = () => change({ fontSize: $("auto-size").checked ? 0 : $("pixels").valueAsNumber, size: 100 });
form.addEventListener("submit", (event) => event.preventDefault());
$("reset-look").addEventListener("click", () => {
    change(Object.fromEntries(LOOK.map((name) => [name, YTLL_DEFAULTS[name]])));
});
function listFonts(fonts) {
    const names = fonts.map((font) => font.displayName || font.fontId);
    if (!(settings.font in YtllCaption.FONTS) && !names.includes(settings.font))
        names.unshift(settings.font);
    $("fonts").replaceChildren(...[...new Set(names)].map((name) => new Option(name, name)));
    show();
}
// ---- settings kept by the server ----------------------------------------------------------------
const PROVIDERS = { claude: "Claude Code", codex: "Codex", muse: "Muse Code", hermes: "Hermes Agent" };
function showServer() {
    for (const field of form.querySelectorAll("[data-server]"))
        field.disabled = !server;
    if (!server) {
        $("translator-note").textContent = "サーバーに再接続しています…";
        return;
    }
    YtllTheme.set(server.theme);
    if (settings.theme !== server.theme)
        change({ theme: server.theme });
    form.elements.namedItem("theme").value = server.theme;
    input("speakers").checked = server.speakers === "on";
    const notes = {
        local: state?.status?.lang && (state.status.lang.split("-")[0] !== "en" || state.status.target !== "ja")
            ? "この動画では端末内翻訳が使えません。" : "端末内翻訳（英語から日本語）",
        off: "訳さない", auto: "自動切り替え（Claude Code が使えない場合に Codex）",
    };
    const provider = server.ai;
    $("translator-note").textContent = provider === "local" || provider === "off" || provider === "auto"
        ? notes[provider]
        : [PROVIDERS[provider], server[`${provider}_model`]].filter(Boolean).join("　");
}
form.addEventListener("change", async (event) => {
    if (!server || !(event.target instanceof HTMLInputElement))
        return;
    const { name, value, checked, dataset } = event.target;
    if (!("server" in dataset))
        return;
    const values = {};
    if (name === "theme")
        values.theme = value;
    else if (name === "speakers")
        values.speakers = checked ? "on" : "off";
    else
        return;
    try {
        server = await ytllApi("/api/settings", values);
        say("");
    }
    catch (error) {
        report(error);
    }
    showServer();
});
// ---- the video that is open ----------------------------------------------------------------------
async function refresh() {
    state = tab?.id !== undefined
        ? await chrome.tabs
            .sendMessage(tab.id, { to: "content", type: "state", panel: !sample.length })
            .catch(() => null)
        : null;
    $("controls").hidden = !state?.videoId;
    $("audio-hint").hidden = !ytllNeedsAudio(state);
    $("return").hidden = !state?.hasVideo;
    if (sampleId !== state?.videoId) {
        sampleId = state?.videoId;
        if (sampleId)
            YtllRecognition.edit($("recognition-edit"), sampleId, ytllApi, () => { sample = []; });
        else
            $("recognition-edit").replaceChildren();
        sample = [];
        show();
        showServer();
    }
    const reloadHint = "ページを再読み込みすると使えます。";
    if (!state?.videoId) {
        $("title").textContent = "YouTube の動画を開いてください";
        if (state === null && tab?.url?.startsWith("https://www.youtube.com/")) {
            say(reloadHint);
        }
        return;
    }
    if ($("status").textContent === reloadHint)
        say("");
    $("title").textContent = state.title;
    // Why there is nothing to read, next to the buttons that would need it.
    const problem = state.cues?.length ? "" : state.status?.problem ?? "";
    if (problem !== shownProblem && (problem || $("status").textContent === shownProblem))
        say(problem);
    shownProblem = problem;
    if (state.cues?.length) {
        const groups = ytllGroup(state.cues, settings.length);
        const now = Math.max(0, ytllIndexAt(groups, state.ms));
        sample = groups.slice(Math.min(now, Math.max(0, groups.length - 3)), now + 3);
        show();
        showServer();
    }
    $("complete").hidden = state.live;
    $("complete").disabled = state.offline;
}
$("return").onclick = async (event) => {
    event.preventDefault();
    if (tab?.id === undefined)
        return;
    await chrome.tabs.update(tab.id, { active: true });
};
$("complete").addEventListener("click", async () => {
    try {
        if (!state?.videoId)
            return;
        await ytllApi(`/api/videos/${state.videoId}/complete`, {});
        say("最後まで作ります。動画を閉じても続きます。");
    }
    catch (error) {
        report(error);
    }
});
for (const name of ["history", "review", "phrases", "practice", "read"]) {
    $(name).addEventListener("click", () => {
        let page = name;
        if (name === "read" || name === "practice") {
            if (!state?.videoId)
                return;
            page += "/" + state.videoId;
            if (name === "read")
                page += "/" + Math.floor(state.ms);
        }
        chrome.tabs.create({ url: PAGE + page });
    });
}
const tabs = [...document.querySelectorAll("[role=tab]")];
function reloadRecognition() {
    const box = $("recognition-edit");
    if (sampleId && box.dataset.dirty !== "true")
        YtllRecognition.edit(box, sampleId, ytllApi, () => { sample = []; });
}
function openTab(chosen) {
    if (chosen.id === "tab-video" && $("video").hidden)
        reloadRecognition();
    for (const each of tabs) {
        const on = each === chosen;
        each.setAttribute("aria-selected", String(on));
        each.tabIndex = on ? 0 : -1;
        $(each.getAttribute("aria-controls")).hidden = !on;
    }
    $("example").hidden = !["tab-lines", "tab-look"].includes(chosen.id);
    localStorage.setItem("ytll-popup", chosen.id);
}
for (const [index, each] of tabs.entries()) {
    each.addEventListener("click", () => openTab(each));
    each.addEventListener("keydown", (event) => {
        const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
        if (!step)
            return;
        const other = tabs.at((index + step) % tabs.length);
        if (!other)
            return;
        openTab(other);
        other.focus();
    });
}
async function showShortcuts() {
    const commands = await chrome.commands.getAll().catch(() => null);
    let missing = false;
    for (const key of document.querySelectorAll("[data-command]")) {
        const command = commands?.find((item) => item.name === key.dataset.command);
        key.textContent = command ? command.shortcut || "未設定" : "確認できません";
        if (command && !command.shortcut)
            missing = true;
    }
    $("shortcut-help").hidden = !missing;
}
;
(async () => {
    showShortcuts();
    const preferred = $("tab-" + location.hash.slice(1)) ?? $(localStorage.getItem("ytll-popup") ?? "");
    openTab(tabs.includes(preferred) ? preferred : $("tab-look"));
    chrome.runtime.sendMessage({ to: "worker", type: "sync" }).catch(() => { });
    settings = ytllSettings((await chrome.storage.local.get("settings")).settings);
    show();
    chrome.fontSettings?.getFontList(listFonts);
    const origin = Number(new URLSearchParams(location.search).get("tab"));
    tab = origin ? await chrome.tabs.get(origin).catch(() => null) : (await chrome.tabs.query({ active: true, currentWindow: true }))[0];
    await refresh();
    let checking = false;
    let connectionError = "";
    async function checkSettings() {
        if (checking)
            return;
        checking = true;
        try {
            server = (await ytllApi("/api/ping")).settings;
            if (connectionError) {
                if ($("status").textContent === connectionError)
                    say("");
                if (!$("video").hidden)
                    reloadRecognition();
                connectionError = "";
            }
        }
        catch (error) {
            server = null;
            connectionError = ytllErrorText(error);
            say(connectionError, true);
        }
        finally {
            checking = false;
            showServer();
        }
    }
    await checkSettings();
    chrome.storage.onChanged.addListener((changes, area) => {
        if (area === "local" && changes.settings) {
            settings = ytllSettings(changes.settings.newValue);
            show();
        }
    });
    window.addEventListener("focus", async () => {
        showShortcuts();
        if (!$("video").hidden)
            reloadRecognition();
        await checkSettings();
    });
    setInterval(() => {
        if (!server && !document.hidden)
            void checkSettings();
        void refresh();
    }, 2000);
})();
export {};
