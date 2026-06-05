// Injected into every page. If this tab was opened to solve a parked challenge,
// show a banner with a "Solved" button and auto-detect common captcha tokens.

(async () => {
  let info;
  try {
    info = await chrome.runtime.sendMessage({ type: "whoami" });
  } catch (error) {
    return;
  }
  if (!info || !info.challenge) return;

  const banner = document.createElement("div");
  banner.style.cssText =
    "position:fixed;top:0;left:0;right:0;z-index:2147483647;background:#14324a;color:#fff;" +
    "padding:10px 14px;font-family:sans-serif;font-size:14px;display:flex;gap:14px;align-items:center;box-shadow:0 2px 6px rgba(0,0,0,.3)";
  const label = document.createElement("span");
  label.textContent = `WebArchiver: solve this ${info.challenge.challenge_kind || "challenge"}, then click →`;
  label.style.flex = "1";

  const button = document.createElement("button");
  button.textContent = "✅ Solved — resume crawl";
  button.style.cssText = "padding:6px 12px;cursor:pointer;border:0;border-radius:4px;background:#2ecc71;color:#053;font-weight:600";
  let sent = false;
  const send = () => {
    if (sent) return;
    sent = true;
    button.textContent = "Sending cookies…";
    chrome.runtime.sendMessage({ type: "solved" });
  };
  button.onclick = send;

  banner.appendChild(label);
  banner.appendChild(button);
  document.documentElement.appendChild(banner);

  // Best-effort auto-detection: most captchas write a long token into a hidden field on success.
  const interval = setInterval(() => {
    const field = document.querySelector(
      'input[name="cf-turnstile-response"], textarea[name="g-recaptcha-response"], textarea[name="h-captcha-response"]'
    );
    if (field && field.value && field.value.length > 20) {
      clearInterval(interval);
      send();
    }
  }, 1500);
})();
