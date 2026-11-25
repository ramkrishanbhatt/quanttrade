const status = document.querySelector("#status");
const button = document.querySelector("#capture");
const receiver = "http://127.0.0.1:8765";

function visibleText(node) {
  const style = window.getComputedStyle(node);
  return style.display !== "none" && style.visibility !== "hidden" ? node.innerText.trim() : "";
}

function extractPage() {
  const tables = [...document.querySelectorAll("table")].map((table, index) => {
    const rows = [...table.querySelectorAll("tr")]
      .map((row) => [...row.querySelectorAll("th, td")].map((cell) => cell.innerText.trim()))
      .filter((cells) => cells.some(Boolean));
    return { index, rows };
  }).filter((table) => table.rows.length);

  return {
    url: location.href,
    title: document.title,
    page_text: visibleText(document.body).slice(0, 300000),
    tables
  };
}

async function checkReceiver() {
  try {
    const response = await fetch(`${receiver}/health`);
    if (!response.ok) throw new Error("not ready");
    status.textContent = "Receiver ready. Open a Chartink or Axis Direct tab and capture it.";
  } catch {
    status.textContent = "Start receiver.py first.\nThen reopen this popup.";
    button.disabled = true;
  }
}

button.addEventListener("click", async () => {
  button.disabled = true;
  status.textContent = "Capturing visible page evidence...";
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const [{ result }] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: extractPage });
    const response = await fetch(`${receiver}/capture`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(result)
    });
    const saved = await response.json();
    if (!response.ok) throw new Error(saved.error || "Capture failed");
    status.textContent = `Saved capture #${saved.capture_id}.\nPage: ${result.title}`;
  } catch (error) {
    status.textContent = `Capture failed: ${error.message}`;
  } finally {
    button.disabled = false;
  }
});

checkReceiver();
