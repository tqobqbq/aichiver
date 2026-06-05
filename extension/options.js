const $ = (id) => document.getElementById(id);

chrome.storage.local.get(["apiBase", "token"]).then(({ apiBase, token }) => {
  $("apiBase").value = apiBase || "";
  $("token").value = token || "";
});

$("save").onclick = async () => {
  await chrome.storage.local.set({ apiBase: $("apiBase").value.trim(), token: $("token").value.trim() });
  $("status").textContent = "Saved.";
};
