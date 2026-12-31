"use strict"
// Keeps the list of subtitles on YouTube's page: beside it on the left, or as a window in the video.
const YtllDock = (() => {
  const STRIP = 44 // px that stay when the list on the left is folded
  const NARROW = 900 // 260px list and 640px for YouTube, including its search and player controls.
  const CSS = `
    :host { color-scheme: inherit; font: 14px/1.6 Roboto, "Noto Sans CJK JP", "Noto Sans JP", sans-serif; }
    .dock { display: grid; grid-template-rows: auto minmax(0, 1fr); overflow: hidden; box-sizing: border-box;
      color: light-dark(#0f0f0f, #f1f1f1); background: light-dark(#ffffff, #0f0f0f);
      border: 1px solid light-dark(#dcdcdc, #3d3d3d); }
    .left { position: fixed; z-index: 2147483646; inset: 0 auto 0 0; border-width: 0 1px 0 0; }
    .inside { position: absolute; min-width: 15rem; border-radius: 6px; pointer-events: auto; }
    .inside.folded { min-width: 0; width: auto !important; height: auto !important; }
    .left.folded { grid-template-rows: minmax(0, 1fr); }
    @media (width < ${NARROW}px) {
      .left { position: relative; z-index: auto; height: max(20rem, 100vh - 56px - max(240px, 56.25vw)); border-width: 1px 0 0; }
      .left.folded { height: auto; border-width: 1px; }
      .left .edge { display: none; }
    }
    header { display: flex; align-items: center; gap: 4px; padding: 4px 4px 4px 12px;
      background: light-dark(#f5f5f5, #212121); }
    h2 { flex: 1; margin: 0; font-size: 14px; font-weight: 600; white-space: nowrap; }
    .inside h2 { cursor: move; touch-action: none; }
    button { display: grid; place-items: center; width: 36px; height: 36px; padding: 0; border: 1px solid transparent;
      border-radius: 6px; background: none; color: inherit; cursor: pointer; }
    button:hover { border-color: light-dark(#767676, #8c8c8c); }
    :focus-visible { outline: 2px solid light-dark(#c00000, #ff8a80); outline-offset: -2px; }
    .left.folded header { padding: 8px 0; align-items: start; justify-content: center; }
    .inside.folded header { padding: 4px; }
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
  let dragging = null
  let place = "none"
  let pushedLayout = ""

  const clamp = (value, low, high) => Math.min(Math.max(value, low), Math.max(low, high))

  function button(label, icon, change) {
    const node = ytllIconButton(label, icon)
    node.addEventListener("click", () => ytllSave(change()))
    return node
  }

  /** Follow the pointer from `node` until it is released, also over the frame. */
  function drag(node, move) {
    node.addEventListener("pointerdown", (event) => {
      if (event.button) return
      event.preventDefault()
      if (dragging) return
      node.setPointerCapture(event.pointerId)
      dragging = node
      frame.style.pointerEvents = "none"
      const from = { x: event.clientX, y: event.clientY, box: { ...settings.listBox }, width: box.offsetWidth }
      const follow = (next) => {
        move(next.clientX - from.x, next.clientY - from.y, from)
        fit()
      }
      node.addEventListener("pointermove", follow)
      node.addEventListener(
        "lostpointercapture",
        () => {
          node.removeEventListener("pointermove", follow)
          if (dragging !== node) return
          dragging = null
          frame.style.pointerEvents = ""
          ytllSave({ listBox: settings.listBox, listWidth: settings.listWidth })
        },
        { once: true },
      )
    })
  }

  function percent(dx, dy) {
    // An inside list moves in the picture area above the fixed caption band.
    return [(dx / (root.clientWidth || 1)) * 100, (dy / (root.clientHeight || 1)) * 100]
  }

  function moveBy(dx, dy, { box: start }) {
    const [x, y] = percent(dx, dy)
    settings.listBox = {
      ...start,
      x: clamp(start.x + x, 0, 100 - start.w),
      y: clamp(start.y + y, 0, 100 - start.h),
    }
  }

  function maxWidth() {
    return Math.min(innerWidth / 2, innerWidth - 640)
  }

  function sizeBy(dx, dy, { box: start, width }) {
    if (place === "left") {
      settings.listWidth = Math.round(clamp(width + dx, 260, maxWidth()))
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
      move(step[0] * 24, step[1] * 24, { box: { ...settings.listBox }, width: box.offsetWidth })
      fit()
      ytllSave({ listBox: settings.listBox, listWidth: settings.listWidth })
    })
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
    const fold = button("字幕の一覧をたたむ", place === "left" ? "collapse" : "fold", () => ({ listFolded: true }))
    const open = button("字幕の一覧を開く", "list", () => ({ listFolded: false }))
    open.className = "open"
    const close = button("字幕の一覧を閉じる", "close", () => ({ list: "none" }))
    header.append(title, open, fold, close)
    frame = document.createElement("iframe")
    frame.title = "字幕の一覧"
    frame.src = chrome.runtime.getURL(`panel.html?place=${place}`)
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
    // On a small screen the fixed captions can use the space above the list.
    shadow.append(style, document.createElement("slot"), box)
  }

  function push(width) {
    // A fixed subtitle strip needs more video height alongside a ~420px chat.
    const columns = width > STRIP && settings.placement === "below" ? 1200 : 1000
    const layout = width ? `${width}/${columns}` : ""
    if (layout === pushedLayout) return
    pushedLayout = layout
    pushed.textContent = width
      ? `ytd-app { margin-left: ${width}px !important; width: calc(100% - ${width}px) !important; }
         #masthead-container.ytd-app, #guide-button-container { left: ${width}px !important; }
         #masthead-container.ytd-app { width: calc(100% - ${width}px) !important; }
         /* The guide is itself a fixed drawer. Offset it once and clip the panel as it slides shut. */
         ytd-mini-guide-renderer, #guide.ytd-app { margin-left: ${width}px !important; }
         #guide.ytd-app { overflow: clip !important; }
         ytd-watch-flexy :is(#columns, #primary, #player-container-outer) { min-width: 0 !important; }
         /* YouTube picks two columns from the viewport, before deducting the list and fixed chat. */
         ytd-watch-flexy > #columns {
           container: ytll-columns / inline-size; flex-wrap: wrap !important;
         }
         @container ytll-columns (width < ${columns}px) {
           #columns > :is(#primary, #secondary) {
             box-sizing: border-box !important; flex: 0 0 100% !important;
             width: 100% !important; min-width: 0 !important; max-width: none !important;
             padding-inline: 16px !important; margin-inline: 0 !important;
           }
         }
         @media (width < ${width + columns}px) {
           ytd-masthead #center { margin-inline: 8px !important; }
           ytd-masthead #center :is(ytd-searchbox, yt-searchbox) { margin-inline-start: 0 !important; }
           /* Keep a replay within reach, above the comments, even on the fixed-panel layout. */
           ytd-watch-flexy[is-two-columns_]:not([theater]):has(#secondary #chat) > #columns {
             padding-inline: 16px !important;
             :is(#primary, #primary-inner, #secondary, #secondary-inner) { display: contents !important; }
             :is(#player, #below, #secondary-inner > *) { flex: 0 0 100%; min-width: 0; }
             #player { order: -2; }
             #chat-container { order: -1; width: 100% !important; margin: 12px 0 0 !important; }
           }
           /* In theater mode a fixed chat reserves space alongside both the player and the columns. */
           ytd-watch-flexy[theater]:has(#columns > #chat-container) {
             #full-bleed-container > #panels-full-bleed-container { width: 0 !important; }
             #columns { padding-inline-end: 0 !important; }
             #columns > #chat-container { order: -1; flex: 0 0 100% !important; }
           }
           ytd-watch-flexy #columns #chat-container > #chat {
             position: relative !important; inset: auto !important;
             width: 100% !important; min-height: 0 !important; max-height: 40vh !important;
           }
         }`
      : ""
    if (!pushed.isConnected) document.head.append(pushed)
    // YouTube measures the player again only when the window says so.
    dispatchEvent(new Event("resize"))
  }

  function fit() {
    const folded = settings.listFolded
    box.className = `dock ${place}${folded ? " folded" : ""}`
    const [title, open, fold, close] = box.firstElementChild.children
    open.hidden = !folded
    title.hidden = folded
    fold.hidden = close.hidden = folded
    frame.hidden = folded
    box.lastElementChild.hidden = folded
    root.style.colorScheme = settings.theme === "auto" ? "light dark" : settings.theme
    if (place === "left") {
      const width = folded ? STRIP : innerWidth < NARROW ? innerWidth : Math.min(settings.listWidth, maxWidth())
      box.style.width = `${width}px`
      root.hidden = Boolean(document.fullscreenElement)
      push(root.hidden || innerWidth < NARROW ? 0 : width)
    } else {
      const { x, y, w, h } = settings.listBox
      Object.assign(box.style, { left: `${x}%`, top: `${y}%`, width: `${w}%`, height: `${h}%` })
    }
  }

  function remove() {
    dragging = null
    root?.remove()
    root = box = frame = null
    push(0)
    pushed.remove()
  }

  // The minimum width of the in-picture list leaves no room for the
  // subtitle controls on a phone. Keep the preference for a wider window.
  const belowOnly = () => innerWidth < NARROW && !document.fullscreenElement

  /** Called on every tick: `player` is null while no video is open. */
  function show(next, player) {
    const wanted = !player ? "none" : next.list === "inside" && belowOnly() ? "left" : next.list
    // A playback tick still has the old coordinates until the pointer is released.
    if (dragging && wanted === place) return
    settings = { ...next }
    if (wanted !== place) {
      if (root) remove()
      place = wanted
    }
    if (place === "none") return
    if (!root) make()
    // On a narrow page the list follows the player in the document. A fixed
    // bottom sheet can cover the controls or the captions on short windows.
    const below = place === "left" && innerWidth < NARROW
    const anchor = below ? player.closest("#full-bleed-container, #player") ?? player : null
    const parent = anchor ? anchor.parentElement : place === "left" ? document.body : player
    if (root.parentElement !== parent || (anchor && anchor.nextSibling !== root)) {
      if (place === "inside") {
        Object.assign(root.style, { position: "absolute", inset: "0", zIndex: 2147483646, pointerEvents: "none" })
      }
      const before = anchor?.nextSibling ?? null
      // Keep the iframe's search and scroll position when the window changes size.
      if (root.isConnected && parent.moveBefore) parent.moveBefore(root, before)
      else parent.insertBefore(root, before)
    }
    fit()
  }

  function belowPlayer() {
    return place === "left" && innerWidth < NARROW && !document.fullscreenElement ? root : null
  }

  // Reserve the wider side of the player for captions, even while resizing.
  function captionSpace(width) {
    if (place !== "inside" || !box || settings.listFolded) return [0, width]
    const left = box.offsetLeft
    const right = left + box.offsetWidth
    return left >= width - right ? [0, left] : [right, width]
  }

  return { show, remove, belowPlayer, belowOnly, captionSpace, narrow: () => innerWidth < NARROW }
})()
