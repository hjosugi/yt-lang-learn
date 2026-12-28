"use strict"
// Light or dark, before the first paint. Loaded in the head by the pages and by the extension.
const YtllTheme = (() => {
  const system = matchMedia("(prefers-color-scheme: dark)")
  const root = document.documentElement
  // The server writes the choice into its page. The extension remembers it here, because its own
  // settings can only be read after the page was already shown.
  let theme = root.dataset.theme || remembered() || "auto"
  // Inside YouTube's page, "auto" means YouTube's own theme.
  let around = new URLSearchParams(location.search).get("around")

  function remembered() {
    try {
      return localStorage.getItem("ytll-theme")
    } catch {
      return null // storage can be closed to a frame inside another site
    }
  }

  function paint() {
    const outside = around ? around === "dark" : system.matches
    const dark = theme === "auto" ? outside : theme === "dark"
    root.dataset.bsTheme = dark ? "dark" : "light"
  }

  function set(next) {
    if (!["auto", "light", "dark"].includes(next)) return
    theme = next
    try {
      localStorage.setItem("ytll-theme", next)
    } catch {}
    paint()
  }

  function follow(page) {
    if (around === page) return
    around = page
    paint()
  }

  system.addEventListener("change", paint)
  paint()
  return { follow, set }
})()
