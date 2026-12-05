let bulkActionRunning = false;

const bulkTools = document.getElementById("bulk-tools");
if (bulkTools) {
    const selectAll = document.getElementById("select-all-bookmarks");
    const bulkDelete = document.getElementById("bulk-delete");
    const moveForm = document.getElementById("move-bookmarks-form");
    const moveSelected = document.getElementById("move-selected");
    const bulkStatus = document.getElementById("bulk-status");
    const bulkErrors = document.getElementById("bulk-errors");
    const categoryCounts = document.querySelectorAll("[data-category-count]");
    const choices = () => Array.from(document.querySelectorAll(".select-bookmark"));

    function updateSelection() {
        const cards = choices();
        const selected = cards.filter(input => input.checked).length;
        selectAll.checked = selected > 0 && selected === cards.length;
        selectAll.indeterminate = selected > 0 && selected < cards.length;
        selectAll.disabled = bulkActionRunning || cards.length === 0;
        bulkDelete.disabled = bulkActionRunning || selected === 0;
        bulkDelete.textContent = selected ? `取消选中的收藏（${selected}）` : "取消选中的收藏";
        if (moveSelected) moveSelected.disabled = bulkDelete.disabled;
        bulkTools.classList.toggle("has-selection", selected > 0 || bulkActionRunning);
    }

    function setRunning(running) {
        bulkActionRunning = running;
        document.querySelectorAll(".card-footer form button, .card-category form button, .select-bookmark")
            .forEach(control => { control.disabled = running; });
        updateSelection();
    }

    function showResultCount() {
        const count = choices().length;
        document.getElementById("visible-bookmark-count").textContent = `${count} 条显示结果`;
        document.getElementById("empty-bookmarks").hidden = count !== 0;
    }

    choices().forEach(input => input.addEventListener("change", updateSelection));
    selectAll.addEventListener("change", () => {
        choices().forEach(input => { input.checked = selectAll.checked; });
        updateSelection();
    });
    updateSelection();

    moveForm?.addEventListener("submit", async event => {
        event.preventDefault();
        if (bulkActionRunning || moveSelected.disabled) return;

        const formData = new FormData(moveForm);
        const destination = formData.get("destination");
        const destinationName = moveForm.elements.destination.selectedOptions[0].textContent.trim();
        setRunning(true);
        bulkStatus.textContent = "正在移动收藏…";
        bulkErrors.hidden = true;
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
                    card.querySelector(".card-category summary").textContent = `分类 · ${destinationName}`;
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
            bulkStatus.textContent = "未能确认移动结果，请刷新页面核对。";
        } finally {
            setRunning(false);
        }
    });

    bulkDelete.addEventListener("click", async () => {
        if (bulkActionRunning) return;
        const selected = choices().filter(input => input.checked);
        const author = bulkTools.dataset.author;
        const scope = author ? ` ${author} 的 ` : " ";
        if (!selected.length || !await showBookmarkDialog(
            `从 X 取消${scope}${selected.length} 条选中的收藏？成功项会移入本地回收站。`
        )) return;

        setRunning(true);
        bulkErrors.replaceChildren();
        bulkErrors.hidden = true;
        let removed = 0;
        let skipped = 0;
        let attempted = 0;
        let stopped = false;

        try {
            for (const input of selected) {
                attempted++;
                bulkStatus.textContent = `正在处理 ${attempted} / ${selected.length}，请保持此页打开。`;
                const response = await fetch(bulkTools.dataset.url, {
                    method: "POST",
                    headers: {Accept: "application/json"},
                    body: new URLSearchParams({tweet_id: input.value, csrf_token: bulkTools.dataset.csrf}),
                });
                const result = await response.json();
                if (!response.ok && response.status !== 404) {
                    throw new Error(`帖子 ${input.value} · ${result.message}`);
                }
                if (response.ok) removed++;
                else skipped++;

                const card = input.closest(".card");
                const count = Array.from(categoryCounts).find(entry => entry.dataset.categoryCount === card.dataset.category);
                if (count) count.textContent = Math.max(0, Number(count.textContent) - 1);
                card.remove();
            }
        } catch (error) {
            stopped = true;
            const item = document.createElement("li");
            item.textContent = error.message;
            bulkErrors.append(item);
            bulkErrors.hidden = false;
        } finally {
            const remaining = selected.length - attempted;
            const outcome = stopped ? "批量取消已停止，1 条失败或待确认。" : "批量取消完成。";
            bulkStatus.textContent = `${outcome}成功 ${removed} 条，已不在本地 ${skipped} 条，未执行 ${remaining} 条。`;
            const total = document.querySelector(".count");
            total.textContent = Math.max(0, Number(total.textContent) - removed - skipped);
            showResultCount();
            setRunning(false);
        }
    });
}
