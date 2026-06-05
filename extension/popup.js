const $ = (id) => document.getElementById(id);
const status = (text) => ($("status").textContent = text);

chrome.storage.local.get(["apiBase", "token"]).then(({ apiBase, token }) => {
  $("apiBase").value = apiBase || "";
  $("token").value = token || "";
});

$("save").onclick = async () => {
  await chrome.storage.local.set({ apiBase: $("apiBase").value.trim(), token: $("token").value.trim() });
  status("Saved.");
};

$("check").onclick = async () => {
  await chrome.storage.local.set({ apiBase: $("apiBase").value.trim(), token: $("token").value.trim() });
  status("Checking…");
  const result = await chrome.runtime.sendMessage({ type: "poll-now" });
  if (!result || !result.ok) status(`No claim (${(result && result.reason) || "error"}).`);
  else status(result.claimed ? "Opened a challenge to solve." : "Nothing queued right now.");
};
