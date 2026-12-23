let bulkActionRunning = false;
let deleteJobRunning = false;
const deleteJobPanel = document.getElementById("delete-job");
const deleteJobStatus = document.getElementById("delete-job-status");
const deleteJobError = document.getElementById("delete-job-error");
let deleteJobTimer;
let deleteJobRead = 0;
let lastDeleteJobId;
let watchedDeleteJobId;

const bulkTools = document.getElementById("bulk-tools");
if (bulkTools) {
    const selectAll = document.getElementById("select-all-bookmarks");
    const bulkDelete = document.getElementById("bulk-delete");
    const moveForm = document.getElementById("move-bookmarks-form");
    const moveSelected = document.getElementById("move-selected");
    const bulkStatus = document.getElementById("bulk-status");
    const categoryCounts = document.querySelectorAll("[data-category-count]");
    const choices = () => Array.from(document.querySelectorAll(".select-bookmark"));

    function updateSelection() {
        const cards = choices();
        const selected = cards.filter(input => input.checked).length;
        selectAll.checked = selected > 0 && selected === cards.length;
        selectAll.indeterminate = selected > 0 && selected < cards.length;
        selectAll.disabled = bulkActionRunning || cards.length === 0;
        bulkDelete.disabled = bulkActionRunning || deleteJobRunning || selected === 0;
        document.querySelectorAll("form[data-background-delete] button").forEach(button => {
            button.disabled = bulkActionRunning || deleteJobRunning;
        });
        bulkDelete.textContent = selected ? uiText(`取消选中的收藏（${selected}）`, `Remove selected bookmarks (${selected})`) : uiText("取消选中的收藏", "Remove selected bookmarks");
        if (moveSelected) moveSelected.disabled = bulkActionRunning || selected === 0;
        bulkTools.classList.toggle("has-selection", selected > 0 || bulkActionRunning);
    }

    function setRunning(running) {
        bulkActionRunning = running;
        document.querySelectorAll(".card-category form button, .select-bookmark")
            .forEach(control => { control.disabled = running; });
        updateSelection();
    }

    choices().forEach(input => input.addEventListener("change", updateSelection));
    selectAll.addEventListener("change", () => {
        choices().forEach(input => { input.checked = selectAll.checked; });
        updateSelection();
    });
    updateSelection();
    bulkTools.addEventListener("delete-job-updated", updateSelection);

    moveForm?.addEventListener("submit", async event => {
        event.preventDefault();
        if (bulkActionRunning || moveSelected.disabled) return;

        const formData = new FormData(moveForm);
        const destination = formData.get("destination");
        const destinationName = moveForm.elements.destination.selectedOptions[0].textContent.trim();
        setRunning(true);
        bulkStatus.textContent = uiText("正在移动收藏…", "Moving bookmarks…");
        try {
            const response = await fetch(moveForm.action, {
                method: "POST", headers: {Accept: "application/json"}, body: new URLSearchParams(formData),
            });
            const result = await response.json();
            if (!response.ok) {
                bulkStatus.textContent = result.message;
                return;
            }

            const moved = new Set(result.moved_ids);
            const leavesView = bulkTools.dataset.category && bulkTools.dataset.category !== destination;
            const cards = Array.from(document.querySelectorAll("[data-bookmark-id]"));
            const remaining = leavesView ? cards.filter(card => !moved.has(card.dataset.bookmarkId)) : cards;
            const toolbarBottom = bulkTools.getBoundingClientRect().bottom;
            const anchor = remaining.find(card => card.getBoundingClientRect().bottom > toolbarBottom) || remaining.at(-1);
            const anchorTop = anchor?.getBoundingClientRect().top;

            for (const card of cards) {
                if (!moved.has(card.dataset.bookmarkId)) continue;
                if (leavesView) {
                    card.remove();
                } else {
                    card.dataset.category = destination;
                    card.querySelector(".card-category summary").textContent = uiText(`分类 · ${destinationName}`, `Category · ${destinationName}`);
                    card.querySelector(".card-category select").value = destination;
                }
            }
            categoryCounts.forEach(count => {
                count.textContent = result.category_counts[count.dataset.categoryCount] ?? 0;
            });
            choices().forEach(input => { input.checked = false; });
            bulkStatus.textContent = result.message;
            showResultCount();
            if (anchor) window.scrollBy(0, anchor.getBoundingClientRect().top - anchorTop);
        } catch (error) {
            bulkStatus.textContent = uiText("未能确认移动结果，请刷新页面核对。", "Could not confirm the move. Refresh to check your library.");
        } finally {
            setRunning(false);
        }
    });

    async function submitDeletion(tweetIds, message) {
        if (!deleteJobPanel) {
            bulkStatus.textContent = uiText("请重新启动 Mac 上的收藏管理器，再提交后台任务。", "Restart the manager on your Mac before submitting the task.");
            return;
        }
        if (bulkActionRunning || deleteJobRunning || !tweetIds.length || !await showBookmarkDialog(message)) return;

        setRunning(true);
        bulkStatus.textContent = uiText("正在提交取消收藏…", "Submitting removal…");
        try {
            const body = new URLSearchParams({csrf_token: bulkTools.dataset.csrf});
            tweetIds.forEach(id => body.append("tweet_id", id));
            const response = await fetch(bulkTools.dataset.url, {
                method: "POST", headers: {Accept: "application/json"}, body,
                keepalive: body.toString().length < 60000,
            });
            const result = await response.json();
            bulkStatus.textContent = result.message;
            if (response.ok) {
                deleteJobRunning = true;
                watchedDeleteJobId = result.id;
                deleteJobPanel.hidden = false;
                deleteJobPanel.toggleAttribute("data-running", true);
                deleteJobStatus.textContent = result.message;
                deleteJobError.hidden = true;
            }
        } catch {
            bulkStatus.textContent = uiText("未能确认任务是否提交，请先查看后台进度。", "Submission could not be confirmed. Check progress before retrying.");
        } finally {
            setRunning(false);
            refreshDeleteStatus();
        }
    }

    bulkDelete.addEventListener("click", () => {
        const selected = choices().filter(input => input.checked);
        const author = bulkTools.dataset.author;
        const scope = author ? ` ${author} 的 ` : " ";
        submitDeletion(selected.map(input => input.value),
            uiText(`从 X 取消${scope}${selected.length} 条选中的收藏？成功项会移入本地回收站。`, `Remove ${selected.length} selected bookmarks${author ? ' from ' + author : ''} from X? Confirmed removals will move to local trash.`));
    });

    document.querySelectorAll("form[data-background-delete]").forEach(form => {
        form.addEventListener("submit", event => {
            event.preventDefault();
            submitDeletion([form.elements.tweet_id.value], form.dataset.confirm);
        });
    });
}

async function refreshDeleteStatus() {
    clearTimeout(deleteJobTimer);
    const read = ++deleteJobRead;
    let refreshAgain = deleteJobRunning || Boolean(watchedDeleteJobId);
    try {
        const response = await fetch(deleteJobPanel.dataset.statusUrl, {cache: "no-store"});
        if (!response.ok) return;
        const job = await response.json();
        if (read !== deleteJobRead) return;

        deleteJobRunning = job.status === "running";
        deleteJobPanel.toggleAttribute("data-running", deleteJobRunning);
        if (job.status === "idle") {
            deleteJobPanel.hidden = true;
            watchedDeleteJobId = null;
            lastDeleteJobId = null;
            refreshAgain = false;
            return;
        }

        if (deleteJobRunning || (lastDeleteJobId !== undefined && lastDeleteJobId !== job.id)) {
            watchedDeleteJobId = job.id;
        }
        lastDeleteJobId = job.id;
        const resolved = job.resolved_ids.length;
        const failed = job.status === "failed";
        const remaining = job.total - resolved - Number(failed);
        deleteJobPanel.hidden = false;
        deleteJobError.hidden = !failed;
        if (failed) {
            deleteJobError.textContent = job.failed_id ? uiText(`帖子 ${job.failed_id} · ${job.error}`, `Post ${job.failed_id} · ${job.error}`) : job.error;
        }
        const summary = deleteJobRunning
            ? uiText(`已处理 ${resolved} / ${job.total} 条。可以离开此页，Mac 会继续处理。`, `Processed ${resolved} / ${job.total}. You can leave this page while your Mac continues.`)
            : uiText(
                `${failed ? "取消收藏已停止。" : "取消收藏完成。"}成功 ${job.removed} 条，已不在本地 ${resolved - job.removed} 条，未处理 ${remaining} 条。`,
                `${failed ? "Removal stopped." : "Removal complete."} Removed: ${job.removed}. Already absent locally: ${resolved - job.removed}. Unprocessed: ${remaining}.`
            );
        if (deleteJobStatus.textContent !== summary) deleteJobStatus.textContent = summary;

        if (watchedDeleteJobId === job.id && !bulkActionRunning) {
            if (resolved) applyDeletedBookmarks(job);
            if (!deleteJobRunning) {
                watchedDeleteJobId = null;
                const submission = document.getElementById("bulk-status");
                if (submission?.textContent.startsWith(uiText("已提交给 Mac", "Submitted to the Mac"))) submission.textContent = "";
            }
        }
        refreshAgain = deleteJobRunning || watchedDeleteJobId === job.id;
    } catch {
        // Polling failure does not interrupt the Mac task.
        refreshAgain = true;
    } finally {
        if (read === deleteJobRead) {
            bulkTools?.dispatchEvent(new Event("delete-job-updated"));
            if (refreshAgain && !document.hidden) deleteJobTimer = setTimeout(refreshDeleteStatus, 2000);
        }
    }
}

function applyDeletedBookmarks(job) {
    const resolved = new Set(job.resolved_ids);
    document.querySelectorAll("[data-bookmark-id]").forEach(card => {
        if (resolved.has(card.dataset.bookmarkId)) card.remove();
    });
    showResultCount();
    document.querySelector(".count").textContent = job.bookmark_count;
    document.querySelectorAll("[data-category-count]").forEach(entry => {
        entry.textContent = job.category_counts[entry.dataset.categoryCount] ?? 0;
    });
}

function showResultCount() {
    const count = document.querySelectorAll(".select-bookmark").length;
    document.getElementById("visible-bookmark-count").textContent = uiText(`${count} 条显示结果`, `${count} results`);
    document.getElementById("empty-bookmarks").hidden = count !== 0;
}

if (deleteJobPanel) {
    window.addEventListener("pageshow", refreshDeleteStatus);
    document.addEventListener("visibilitychange", () => {
        if (!document.hidden) refreshDeleteStatus();
    });
}
