const syncForm = document.getElementById("sync-form");
if (syncForm) {
    const syncButtons = syncForm.querySelectorAll("button");
    const syncMessage = document.getElementById("sync-message");
    const syncSummary = document.getElementById("sync-summary");
    const syncReconcile = document.getElementById("sync-reconcile");
    const syncCoverage = document.getElementById("sync-coverage");
    const statusUrl = JSON.parse(document.getElementById("sync-status-url").textContent);
    const coverageMessages = {
        empty_repeated_cursor: uiText("X 返回了重复的空白页，复查未能核对同一个尾部。", "X repeated an empty page. The end could not be verified."),
        missing_next_page: uiText("X 的分页还有下一页，本轮没能读到。", "The next X page could not be read."),
        cursor_loop: uiText("X 的分页回到了读过的页面，尚未确认末页。", "Pagination returned to an earlier page. The end is unconfirmed."),
    };
    let syncTimer;

    function showSyncState(state) {
        clearTimeout(syncTimer);
        const running = state.status === "running";
        const completed = state.status === "completed";
        syncButtons.forEach(button => { button.disabled = running; });
        syncMessage.textContent = state.message;
        syncSummary.hidden = !completed;
        if (completed) {
            syncSummary.textContent = uiText(`已读 ${state.total} 条，新增 ${state.added} 条，跳过 ${state.total - state.added} 条。`, `Read: ${state.total}. Added: ${state.added}. Skipped: ${state.total - state.added}.`);
        }
        syncReconcile.hidden = !completed || !state.reconcile_message;
        syncReconcile.textContent = state.reconcile_message || "";
        syncCoverage.hidden = !completed || state.capture_status !== "incomplete";
        if (!syncCoverage.hidden) {
            if (state.stop_reason === "capture_timeout") {
                syncCoverage.textContent = uiText("已达到本轮采集时限，尚未确认末页。", "Capture timed out before the final page was confirmed.");
            } else {
                syncCoverage.textContent = coverageMessages[state.reason] || uiText("本轮未能确认采集完整。", "Capture completeness could not be confirmed.");
            }
        }
        if (running) syncTimer = setTimeout(readSyncStatus, 1000);
    }

    async function readSyncStatus() {
        try {
            const response = await fetch(statusUrl, {cache: "no-store"});
            if (!response.ok) throw new Error("status unavailable");
            showSyncState(await response.json());
        } catch (error) {
            syncMessage.textContent = uiText("正在重新连接本地管理器…", "Reconnecting to the local manager…");
            syncTimer = setTimeout(readSyncStatus, 2000);
        }
    }

    syncForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (syncButtons[0].disabled) return;
        const data = new FormData(syncForm, event.submitter);
        showSyncState({status: "running", message: uiText("正在启动同步…", "Starting sync…")});
        clearTimeout(syncTimer);
        try {
            const response = await fetch(syncForm.action, {method: "POST", body: data});
            const state = await response.json();
            if (response.ok || response.status === 409) {
                showSyncState(state);
            } else {
                showSyncState({status: "error", message: state.message || uiText("无法启动同步。", "Could not start sync.")});
            }
        } catch (error) {
            readSyncStatus();
        }
    });

    showSyncState(JSON.parse(document.getElementById("sync-state").textContent));
}
