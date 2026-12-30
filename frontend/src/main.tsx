import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./styles/app.css";

// Keep --app-height synced with the visible viewport so Android/iOS virtual keyboards
// never overlap the bottom chat composer.
let maxViewportHeight = 0;
function syncViewportHeight(): void {
  const vv = window.visualViewport;
  const height = Math.round(vv ? vv.height : window.innerHeight);
  if (height <= 0) return;
  maxViewportHeight = Math.max(maxViewportHeight, height);
  document.documentElement.style.setProperty("--app-height", `${height}px`);
  const keyboardOpen = window.innerWidth <= 900 && maxViewportHeight - height > 140;
  document.documentElement.classList.toggle("keyboard-open", keyboardOpen);
  if (vv && vv.offsetTop > 0) {
    window.scrollTo(0, 0);
  }
}

syncViewportHeight();
window.visualViewport?.addEventListener("resize", syncViewportHeight);
window.visualViewport?.addEventListener("scroll", syncViewportHeight);
window.addEventListener("resize", syncViewportHeight);
window.addEventListener("orientationchange", () => {
  maxViewportHeight = 0;
  window.setTimeout(syncViewportHeight, 150);
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>
);

if ("serviceWorker" in navigator && import.meta.env.PROD) {
  window.addEventListener("load", () => {
    void navigator.serviceWorker.register("/sw.js").catch(() => {
      // Ignore registration failure on insecure non-localhost HTTP origins
    });
  });
}
