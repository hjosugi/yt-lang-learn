"use strict"
// Keeps the list of subtitles on YouTube's page: beside it on the left, or as a window in the video.
const YtllDock = (() => {
  const STRIP = 44 // px that stay when the list on the left is folded
  const CSS = `
    :host { color-scheme: inherit; font: 14px/1.6 Roboto, "Noto Sans CJK JP", "Noto Sans JP", sans-serif; }
    .dock { display: grid; grid-template-rows: auto minmax(0, 1fr); overflow: hidden; box-sizing: border-box;
      color: light-dark(#0f0f0f, #f1f1f1); background: light-dark(#ffffff, #0f0f0f);
      border: 1px solid light-dark(#dcdcdc, #3d3d3d); }
    .left { position: fixed; z-index: 2010; inset: 0 auto 0 0; border-width: 0 1px 0 0; }
    .inside { position: absolute; min-width: 15rem; border-radius: 6px; pointer-events: auto; }
    .inside.folded { min-width: 0; width: auto !important; height: auto !important; }
    .left.folded { grid-template-rows: minmax(0, 1fr); }
    header { display: flex; align-items: center; gap: 4px; padding: 4px 4px 4px 12px;
      background: light-dark(#f5f5f5, #212121); }
    h2 { flex: 1; margin: 0; font-size: 14px; font-weight: 600; white-space: nowrap; }
    .inside h2 { cursor: move; touch-action: none; }
    button { padding: 4px 10px; border: 1px solid transparent; border-radius: 6px; background: none; color: inherit;
      font: inherit; cursor: pointer; white-space: nowrap; }
    button:hover { border-color: light-dark(#767676, #8c8c8c); }
    :focus-visible { outline: 2px solid light-dark(#c00000, #ff8a80); outline-offset: -2px; }
    .left.folded header { padding: 8px 0; align-items: start; justify-content: center; }
    .left.folded header button { writing-mode: vertical-rl; padding: 12px 4px; }
    iframe { display: block; width: 100%; height: 100%; border: 0; }
    .edge { position: absolute; touch-action: none; }
    .left .edge { inset: 0 0 0 auto; width: 8px; cursor: col-resize; }
    .inside .edge { inset: auto 0 0 auto; width: 20px; height: 20px; cursor: nwse-resize; }
    .inside .edge::after { content: ""; position: absolute; inset: 6px 4px 4px 6px;
      border: solid light-dark(#767676, #8c8c8c); border-width: 0 2px 2px 0; }
    .edge:hover { background: light-dark(rgb(0 0 0 / .12), rgb(255 255 255 / .2)); }
    [hidden] { display: none; }`
  // YouTube's page gives way, so that nothing of it is covered.
  const pushed = document.createElement("style")
  let root = null
  let box = null
  let frame = null
  let settings = null
  let place = "none"
  let wide = 0

  const clamp = (value, low, high) => Math.min(Math.max(value, low), Math.max(low, high))

  function button(label, change) {
    const node = document.createElement("button")
    node.type = "button"
    node.textContent = label
    node.addEventListener("click", () => ytllSave(change()))
    return node
  }

  /** Follow the pointer from `node` until it is released, also over the frame. */
  function drag(node, move) {
    node.addEventListener("pointerdown", (event) => {
      if (event.button) return
      event.preventDefault()
      node.setPointerCapture(event.pointerId)
      const from = { x: event.clientX, y: event.clientY, box: { ...settings.listBox }, width: settings.listWidth }
      const follow = (next) => {
        move(next.clientX - from.x, next.clientY - from.y, from)
        fit()
      }
      node.addEventListener("pointermove", follow)
      node.addEventListener(
        "lostpointercapture",
        () => {
          node.removeEventListener("pointermove", follow)
          ytllSave({ listBox: settings.listBox, listWidth: settings.listWidth })
        },
        { once: true },
      )
    })
  }

  function percent(dx, dy) {
    const host = root.parentElement
    return [(dx / (host.clientWidth || 1)) * 100, (dy / (host.clientHeight || 1)) * 100]
  }

  function moveBy(dx, dy, { box: start }) {
    const [x, y] = percent(dx, dy)
    settings.listBox = {
      ...start,
      x: clamp(start.x + x, 0, 100 - start.w),
      y: clamp(start.y + y, 0, 100 - start.h),
    }
  }

  function sizeBy(dx, dy, { box: start, width }) {
    if (place === "left") {
      settings.listWidth = Math.round(clamp(width + dx, 260, innerWidth * 0.5))
      return
    }
    const [w, h] = percent(dx, dy)
    settings.listBox = {
      ...start,
      w: clamp(start.w + w, 16, 100 - start.x),
      h: clamp(start.h + h, 25, 100 - start.y),
    }
  }

  function arrows(node, move) {
    node.addEventListener("keydown", (event) => {
      const step = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key]
      if (!step) return
      event.preventDefault()
      event.stopPropagation()
      move(step[0] * 24, step[1] * 24, { box: { ...settings.listBox }, width: settings.listWidth })
      fit()
      ytllSave({ listBox: settings.listBox, listWidth: settings.listWidth })
    })
  }

  /** What surrounds the list: the video is dark, the page is as YouTube was set. */
  function around(where) {
    return where === "inside" || document.documentElement.hasAttribute("dark") ? "dark" : "light"
  }

  function make() {
    root = document.createElement("div")
    root.id = "ytll-dock"
    const shadow = root.attachShadow({ mode: "open" })
    const style = document.createElement("style")
    style.textContent = CSS
    box = document.createElement("section")
    box.setAttribute("aria-label", "字幕の一覧")
    const header = document.createElement("header")
    const title = document.createElement("h2")
    title.textContent = "字幕の一覧"
    const fold = button("たたむ", () => ({ listFolded: true }))
    const open = button("字幕の一覧を開く", () => ({ listFolded: false }))
    open.className = "open"
    const close = button("閉じる", () => ({ list: "none" }))
    header.append(title, open, fold, close)
    frame = document.createElement("iframe")
    frame.title = "字幕の一覧"
    frame.src = chrome.runtime.getURL(`panel.html?place=${place}&around=${around(place)}`)
    const edge = document.createElement("div")
    edge.className = "edge"
    edge.tabIndex = 0
    edge.setAttribute("role", "separator")
    edge.setAttribute("aria-label", "字幕の一覧の大きさ")
    if (place === "inside") {
      title.tabIndex = 0
      title.title = "ドラッグか矢印キーで動かす"
      drag(title, moveBy)
      arrows(title, moveBy)
      // Clicks here belong to the list, not to the video under it.
      for (const type of ["click", "dblclick", "mousedown", "pointerdown", "keydown", "wheel"]) {
        root.addEventListener(type, (event) => event.stopPropagation())
      }
    }
    drag(edge, sizeBy)
    arrows(edge, sizeBy)
    box.append(header, frame, edge)
    shadow.append(style, box)
  }

  function push(width) {
    if (width === wide) return
    wide = width
    pushed.textContent = width
      ? `ytd-app { margin-left: ${width}px !important; width: calc(100% - ${width}px) !important; }
         #masthead-container.ytd-app, #guide-button-container, tp-yt-app-drawer { left: ${width}px !important; }
         #masthead-container.ytd-app { width: calc(100% - ${width}px) !important; }
         ytd-mini-guide-renderer, #guide.ytd-app { margin-left: ${width}px !important; }
         /* These widths are chosen for the whole window, not for what is left of it. */
         ytd-watch-flexy :is(#columns, #primary, #player-container-outer) { min-width: 0 !important; }`
      : ""
    if (!pushed.isConnected) document.head.append(pushed)
    // YouTube measures the player again only when the window says so.
    dispatchEvent(new Event("resize"))
  }

  function fit() {
    const folded = settings.listFolded
    box.className = `dock ${place}${folded ? " folded" : ""}`
    const [title, open, fold, close] = box.firstElementChild.children
    title.hidden = open.hidden === false && folded
    open.hidden = !folded
    title.hidden = folded
    fold.hidden = close.hidden = folded
    frame.hidden = folded
    box.lastElementChild.hidden = folded
    root.style.colorScheme = settings.theme === "auto" ? around(place) : settings.theme
    if (place === "left") {
      const width = folded ? STRIP : Math.min(settings.listWidth, innerWidth * 0.5)
      box.style.width = `${width}px`
      root.hidden = Boolean(document.fullscreenElement)
      push(root.hidden ? 0 : width)
    } else {
      const { x, y, w, h } = settings.listBox
      Object.assign(box.style, { left: `${x}%`, top: `${y}%`, width: `${w}%`, height: `${h}%` })
    }
  }

  function remove() {
    root?.remove()
    root = box = frame = null
    push(0)
    pushed.remove()
    wide = 0
  }

  /** Called on every tick: `player` is null while no video is open. */
  function show(next, player) {
    settings = { ...next }
    const wanted = player ? settings.list : "none"
    if (wanted !== place) {
      if (root) remove()
      place = wanted
    }
    if (place === "none") return
    if (!root) make()
    const parent = place === "left" ? document.body : player
    if (root.parentElement !== parent) {
      if (place === "inside") {
        Object.assign(root.style, { position: "absolute", inset: "0", zIndex: 2147483646, pointerEvents: "none" })
      }
      parent.append(root)
    }
    fit()
  }

  return { around: () => around(place), show, remove }
})()
