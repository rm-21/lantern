// share.js: a note page's Share link, which gives the note as one Markdown file (DESIGN.md §3.4).
//
// Where the device has a share sheet that takes files (phones, some computers), the file goes there;
// otherwise, or when the sheet fails, the link downloads it. The file is fetched as the reader
// reaches for the link, as the share sheet opens only straight from the click. Without scripts, or
// without a share sheet, the link downloads it as the renderer wrote it.

/** Start the page's Share link, if it has one. */
export function startShare() {
  const link = document.querySelector("a.lt-share");
  if (link === null || !navigator.canShare) return;
  let file = null; // null, then the fetch on its way, then the File (back to null if the fetch failed)
  const prepare = () => {
    if (file !== null) return;
    file = fetch(link.href)
      .then((response) => (response.ok ? response.blob() : Promise.reject(new Error(String(response.status)))))
      .then((blob) => new File([blob], link.download, { type: "text/plain" }))
      .then((ready) => (file = ready))
      .catch(() => (file = null));
  };
  for (const event of ["pointerenter", "touchstart", "focus"]) link.addEventListener(event, prepare, { passive: true });
  let download = false; // the next click downloads the file: the share sheet can't have it
  let sharing = false; // the sheet is open, or about to be: a second click waits for it
  link.addEventListener("click", (event) => {
    if (download || file === null) {
      download = false;
      return; // the link downloads it
    }
    event.preventDefault();
    if (sharing) return;
    sharing = true;
    Promise.resolve(file) // still on its way when the click came quickly
      .then((ready) => {
        if (!(ready instanceof File) || !navigator.canShare({ files: [ready] })) throw new Error("download it");
        return navigator.share({ files: [ready], title: document.title });
      })
      .catch((error) => {
        if (error.name === "AbortError") return; // the reader closed the sheet
        download = true;
        link.click();
      })
      .finally(() => {
        sharing = false;
      });
  });
}
