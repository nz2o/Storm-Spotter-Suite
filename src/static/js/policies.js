// Keep signup and agreement forms intact while a reader checks a policy.
(() => {
  const dialog = document.getElementById("policy-popup");
  if (!dialog?.showModal) return;
  const body = dialog.querySelector(".report-dialog-body");
  let pending;
  dialog.addEventListener("close", () => pending?.abort());
  document.addEventListener("click", async event => {
    const link = event.target.closest('a[href^="/policies/"]');
    if (!link || event.defaultPrevented || event.button || event.ctrlKey ||
        event.metaKey || event.shiftKey || event.altKey || link.hash) return;
    event.preventDefault();
    pending?.abort();
    const request = pending = new AbortController();
    body.textContent = "Loading policy…";
    if (!dialog.open) dialog.showModal();
    const url = new URL(link.href);
    url.searchParams.set("popup", "1");
    try {
      const response = await fetch(url, {signal: request.signal, cache: "no-store"});
      if (!response.ok || response.redirected) throw new Error();
      const html = await response.text();
      if (request.signal.aborted) return;
      body.innerHTML = html;
      dialog.scrollTop = 0;
    } catch {
      if (request.signal.aborted) return;
      const fallback = document.createElement("a");
      fallback.href = link.href;
      fallback.target = "_blank";
      fallback.rel = "noopener";
      fallback.textContent = "Open the policy in a new tab";
      body.replaceChildren(fallback);
    }
  });
})();
