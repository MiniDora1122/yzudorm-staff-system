const outlookLink = document.getElementById("work-log-open-outlook");
const mailContent = document.getElementById("work-log-mail-content");
const copyStatus = document.getElementById("work-log-copy-status");

outlookLink.addEventListener("click", async () => {
  if (navigator.clipboard?.write && typeof ClipboardItem !== "undefined") {
    try {
      await navigator.clipboard.write([new ClipboardItem({
        "text/html": new Blob([mailContent.innerHTML], { type: "text/html" }),
        "text/plain": new Blob([mailContent.innerText], { type: "text/plain" }),
      })]);
      copyStatus.textContent = "已複製 Email 內文，請切換至 Outlook 並貼上。";
      return;
    } catch {
      // A browser without clipboard permission may still allow copying a selection.
    }
  }

  const selection = window.getSelection();
  const range = document.createRange();
  range.selectNodeContents(mailContent);
  selection.removeAllRanges();
  selection.addRange(range);
  if (document.execCommand("copy")) {
    selection.removeAllRanges();
    copyStatus.textContent = "已複製 Email 內文，請切換至 Outlook 並貼上。";
  } else {
    copyStatus.textContent = "請回到此頁，複製已選取的內文，再貼到 Outlook。";
  }
});
