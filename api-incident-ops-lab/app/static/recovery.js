function pollRecovery() {
  const output = document.getElementById("recovery-output");
  if (!output || output.dataset.poll !== "true") return;

  async function refresh() {
    if (!document.hidden && !output.contains(document.activeElement)) {
      try {
        const url = new URL(window.location.href);
        url.searchParams.set("run_id", output.dataset.run);
        const response = await fetch(url, { cache: "no-store" });
        if (response.ok) {
          const snapshot = new DOMParser().parseFromString(await response.text(), "text/html");
          const updated = snapshot.getElementById("recovery-output");
          if (updated) output.replaceChildren(...updated.childNodes);
        }
      } catch (error) {
        console.debug("Recovery dashboard refresh failed", error.name);
      }
    }
    window.setTimeout(refresh, 1500);
  }

  window.setTimeout(refresh, 1500);
}

pollRecovery();
