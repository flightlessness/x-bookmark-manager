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
const unbookmarkFailures = document.getElementById("unbookmark-failures");
const moreCards = document.getElementById("load-cards");
const deleteStartUrl = bulkTools?.dataset.url || unbookmarkFailures?.dataset.startUrl || deleteJobPanel?.dataset.startUrl;
const deleteCsrf = bulkTools?.dataset.csrf || unbookmarkFailures?.dataset.csrf || deleteJobPanel?.dataset.csrf;
// These IDs are fixed at render time. New sync results cannot enter a pending selection.
const pendingCards = new Set(JSON.parse(document.getElementById("pending-cards")?.textContent || "[]"));
let pendingSelected = false;
if (bulkTools) {
    const selectAll = document.getElementById("select-all-bookmarks");
    const bulkDelete = document.getElementById("bulk-delete");
    const refetchSelected = document.getElementById("refetch-selected");
    const moveForm = document.getElementById("move-bookmarks-form");
    const moveSelected = document.getElementById("move-selected");
    const bulkStatus = document.getElementById("bulk-status");
    const categoryCounts = document.querySelectorAll("[data-category-count]");
    const choices = () => Array.from(document.querySelectorAll(".select-bookmark"));
    const canSelect = Boolean(selectAll && bulkDelete);

    function updateSelection() {
        const cards = choices();
        const total = cards.length + pendingCards.size;
        const selected = cards.filter(input => input.checked).length + (pendingSelected ? pendingCards.size : 0);
        selectAll.checked = selected > 0 && selected === total;
        selectAll.indeterminate = selected > 0 && selected < total;
        selectAll.disabled = bulkActionRunning || total === 0;
        bulkDelete.disabled = bulkActionRunning || deleteJobRunning || selected === 0;
        document.querySelectorAll("form[data-background-delete] button").forEach(button => {
            button.disabled = bulkActionRunning || deleteJobRunning;
        });
        bulkDelete.textContent = selected ? uiText(`取消选中的收藏（${selected}）`, `Remove selected bookmarks (${selected})`) : uiText("取消选中的收藏", "Remove selected bookmarks");
        if (moveSelected) moveSelected.disabled = bulkActionRunning || selected === 0;
        if (refetchSelected) {
            refetchSelected.disabled = bulkActionRunning || selected === 0 || refetchSelected.dataset.busy === "1";
            refetchSelected.textContent = selected
                ? uiText(`重新获取信息（${selected}）`, `Refetch selected details (${selected})`)
                : uiText("重新获取信息", "Refetch selected details");
        }
        bulkTools.classList.toggle("has-selection", selected > 0 || bulkActionRunning);
    }

    function setRunning(running) {
        bulkActionRunning = running;
        document.querySelectorAll(".card-category form button, .select-bookmark")
            .forEach(control => { control.disabled = running; });
        updateSelection();
    }

    const grid = document.getElementById("bookmark-grid");
    if (canSelect && grid) {
        grid.addEventListener("change", event => {
            if (event.target.matches(".select-bookmark")) updateSelection();
        });
        selectAll.addEventListener("change", () => {
            pendingSelected = selectAll.checked;
            choices().forEach(input => { input.checked = selectAll.checked; });
            updateSelection();
        });
        updateSelection();
        bulkTools.addEventListener("delete-job-updated", updateSelection);
        bulkTools.addEventListener("fetch-updated", updateSelection);
    }

    let revision = 0;
    let cardObserver = null;
    async function loadBatch() {
        if (moreCards.disabled || !pendingCards.size) return;
        const {limit, query, order, author, url} = moreCards.dataset;
        const batch = [];
        for (const id of pendingCards) {
            batch.push(id);
            if (batch.length === Number(limit)) break;
        }
        const body = new URLSearchParams({
            csrf_token: bulkTools.dataset.csrf, q: query, category: bulkTools.dataset.category, author, order
        });
        batch.forEach(id => body.append("tweet_id", id));
        moreCards.disabled = true;
        cardObserver?.unobserve(moreCards);
        const version = revision;
        let loaded = false;
        try {
            const response = await fetch(url, {method: "POST", body, cache: "no-store", signal: AbortSignal.timeout(15000)});
            if (!response.ok || response.redirected) throw new Error("Loading bookmarks failed");
            const template = document.createElement("template");
            template.innerHTML = await response.text();
            if (version !== revision) return; // A move changed the requested cards. Retry on demand.
            for (const card of template.content.querySelectorAll("[data-bookmark-id]")) {
                const id = card.dataset.bookmarkId;
                if (!pendingCards.has(id) || !batch.includes(id)) {
                    card.remove();
                    continue;
                }
                card.querySelector(".select-bookmark").checked = pendingSelected;
            }
            batch.forEach(id => pendingCards.delete(id));
            grid.append(template.content);
            setRunning(bulkActionRunning);
            showResultCount();
            moreCards.textContent = uiText("加载更多收藏", "Load more bookmarks");
            loaded = true;
        } catch {
            moreCards.textContent = uiText("加载失败，点击重试", "Loading failed. Try again");
        } finally {
            moreCards.disabled = false;
            if (loaded && pendingCards.size) cardObserver?.observe(moreCards);
        }
    }

    if (moreCards) {
        moreCards.addEventListener("click", loadBatch);
        if ("IntersectionObserver" in window) {
            cardObserver = new IntersectionObserver(entries => {
                if (entries.some(entry => entry.isIntersecting)) loadBatch();
            }, {rootMargin: "800px"});
            cardObserver.observe(moreCards);
        }
    }

    moveForm?.addEventListener("submit", async event => {
        event.preventDefault();
        if (bulkActionRunning || moveSelected.disabled) return;

        const formData = new FormData(moveForm);
        if (pendingSelected) pendingCards.forEach(id => formData.append("tweet_id", id));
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
            revision++;
            pendingSelected = false;
            if (leavesView) moved.forEach(id => pendingCards.delete(id));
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

    if (canSelect && grid) {
        bulkDelete.addEventListener("click", () => {
            const selected = choices().filter(input => input.checked).map(input => input.value);
            if (pendingSelected) pendingCards.forEach(id => selected.push(id));
            const author = bulkTools.dataset.author;
            const scope = author ? ` ${author} 的 ` : " ";
            submitDeletion(selected,
                uiText(`从 X 取消${scope}${selected.length} 条选中的收藏？成功项会移入本地回收站。`, `Remove ${selected.length} selected bookmarks${author ? ' from ' + author : ''} from X? Confirmed removals will move to local trash.`));
        });
        refetchSelected?.addEventListener("click", async () => {
            if (refetchSelected.disabled) return;
            const selected = choices().filter(input => input.checked).map(input => input.value);
            if (pendingSelected) pendingCards.forEach(id => selected.push(id));
            if (!selected.length) return;
            refetchSelected.dataset.busy = "1";
            updateSelection();
            if (typeof startFetch === "function") await startFetch("selected", selected);
            if (refetchSelected.dataset.busy === "1") {
                refetchSelected.dataset.busy = "";
                updateSelection();
            }
        });

        grid.addEventListener("submit", event => {
            const form = event.target;
            if (!form.matches("form[data-background-delete]")) return;
            event.preventDefault();
            submitDeletion([form.elements.tweet_id.value], form.dataset.confirm);
        });
    }
}

async function submitDeletion(tweetIds, message) {
    const bulkStatus = document.getElementById("bulk-status");
    if (!deleteJobPanel) {
        const notice = bulkStatus || deleteJobStatus;
        if (notice) notice.textContent = uiText("请重新启动 Mac 上的收藏管理器，再提交后台任务。", "Restart the manager on your Mac before submitting the task.");
        return;
    }
    if (bulkActionRunning || deleteJobRunning || !tweetIds.length || !await showBookmarkDialog(message)) return;

    bulkActionRunning = true;
    document.querySelectorAll("#retry-last-unbookmark, #retry-all-unbookmark").forEach(button => { button.disabled = true; });
    bulkTools?.dispatchEvent(new Event("delete-job-updated"));
    if (bulkStatus) bulkStatus.textContent = uiText("正在提交取消收藏…", "Submitting removal…");
    try {
        const body = new URLSearchParams({csrf_token: deleteCsrf});
        tweetIds.forEach(id => body.append("tweet_id", id));
        const response = await fetch(deleteStartUrl, {
            method: "POST", headers: {Accept: "application/json"}, body,
            keepalive: body.toString().length < 60000,
        });
        const result = await response.json();
        if (bulkStatus) bulkStatus.textContent = result.message;
        else if (deleteJobStatus) deleteJobStatus.textContent = result.message;
        if (response.ok) {
            deleteJobRunning = true;
            watchedDeleteJobId = result.id;
            deleteJobPanel.hidden = false;
            deleteJobPanel.toggleAttribute("data-running", true);
            deleteJobStatus.textContent = result.message;
            deleteJobError.hidden = true;
        }
    } catch {
        const fail = uiText("未能确认任务是否提交，请先查看后台进度。", "Submission could not be confirmed. Check progress before retrying.");
        if (bulkStatus) bulkStatus.textContent = fail;
        else if (deleteJobStatus) deleteJobStatus.textContent = fail;
    } finally {
        bulkActionRunning = false;
        bulkTools?.dispatchEvent(new Event("delete-job-updated"));
        refreshDeleteStatus();
    }
}

function retryIds(button) {
    const source = document.getElementById(`${button.id}-ids`);
    try {
        const ids = JSON.parse(source?.textContent || "[]");
        return Array.isArray(ids) ? ids : [];
    } catch {
        return [];
    }
}

document.getElementById("retry-last-unbookmark")?.addEventListener("click", event => {
    const ids = retryIds(event.currentTarget);
    submitDeletion(ids, uiText(
        `重试上一轮尚未完成的 ${ids.length} 条取消收藏？成功项会移入本地回收站。`,
        `Retry ${ids.length} unfinished removals from the last batch? Confirmed removals will move to local trash.`
    ));
});
document.getElementById("retry-all-unbookmark")?.addEventListener("click", event => {
    const ids = retryIds(event.currentTarget);
    submitDeletion(ids, uiText(
        `重试全部 ${ids.length} 条取消失败的收藏？成功项会移入本地回收站。`,
        `Retry all ${ids.length} failed removals? Confirmed removals will move to local trash.`
    ));
});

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
        document.querySelectorAll("#retry-last-unbookmark, #retry-all-unbookmark").forEach(button => {
            button.disabled = deleteJobRunning || bulkActionRunning;
        });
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
        const failedIds = job.failed_ids || (job.failed_id ? [job.failed_id] : []);
        const processed = resolved + failedIds.length;
        const local = job.local_removed || 0;
        const absent = resolved - job.removed - local;
        const failed = job.status === "failed";
        const remaining = Math.max(0, job.total - processed);
        deleteJobPanel.hidden = false;
        deleteJobError.hidden = !failed;
        if (failed) {
            deleteJobError.textContent = job.failed_id ? uiText(`帖子 ${job.failed_id} · ${job.error}`, `Post ${job.failed_id} · ${job.error}`) : job.error;
        }
        const summary = deleteJobRunning
            ? uiText(`已处理 ${processed} / ${job.total} 条。可以离开此页，Mac 会继续处理。`, `Processed ${processed} / ${job.total}. You can leave this page while your Mac continues.`)
            : uiText(
                `${remaining ? "取消收藏已停止。" : "取消收藏完成。"}已核对取消 ${job.removed} 条，仅本地移除 ${local} 条，已不在本地 ${absent} 条，失败 ${failedIds.length} 条，未处理 ${remaining} 条。`,
                `${remaining ? "Removal stopped." : "Removal complete."} Removed: ${job.removed}. Local only: ${local}. Already absent locally: ${absent}. Failed: ${failedIds.length}. Unprocessed: ${remaining}.`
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
    resolved.forEach(id => pendingCards.delete(id));
    document.querySelectorAll("[data-bookmark-id]").forEach(card => {
        if (resolved.has(card.dataset.bookmarkId)) card.remove();
    });
    showResultCount();
    const bookmarkCount = document.getElementById("home-bookmark-count");
    if (bookmarkCount) bookmarkCount.textContent = job.bookmark_count;
    document.querySelectorAll("[data-category-count]").forEach(entry => {
        entry.textContent = job.category_counts[entry.dataset.categoryCount] ?? 0;
    });
}

function showResultCount() {
    const count = document.querySelectorAll(".select-bookmark").length + pendingCards.size;
    if (moreCards) moreCards.hidden = pendingCards.size === 0;
    document.getElementById("visible-bookmark-count").textContent = uiText(`${count} 条显示结果`, count === 1 ? "1 result" : `${count} results`);
    document.getElementById("empty-bookmarks").hidden = count !== 0;
}

if (deleteJobPanel) {
    window.addEventListener("pageshow", refreshDeleteStatus);
    document.addEventListener("visibilitychange", () => {
        if (!document.hidden) refreshDeleteStatus();
    });
}
