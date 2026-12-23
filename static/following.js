(() => {
    const cards = document.querySelector("[data-following-cards]");
    if (!cards) return;
    const selectAll = document.getElementById("following-select-all");
    const sentinel = document.getElementById("following-more");
    const status = document.getElementById("following-load-status");
    const retry = document.getElementById("following-load-retry");
    const checkboxSelector = 'input[form="following-batch"]';
    const loaded = new Set(Array.from(cards.children, card => card.dataset.accountId));
    let next = cards.dataset.nextUrl;
    let loading = false;

    function updateSelection() {
        const boxes = Array.from(cards.querySelectorAll(checkboxSelector));
        const selected = boxes.filter(box => box.checked).length;
        selectAll.checked = selected > 0 && selected === boxes.length;
        selectAll.indeterminate = selected > 0 && selected < boxes.length;
    }

    selectAll.addEventListener("change", () => {
        cards.querySelectorAll(checkboxSelector).forEach(box => { box.checked = selectAll.checked; });
    });
    cards.addEventListener("change", event => {
        if (event.target.matches(checkboxSelector)) updateSelection();
    });

    const observer = typeof IntersectionObserver === "function" ? new IntersectionObserver(entries => {
        if (entries.some(entry => entry.isIntersecting)) loadMore();
    }, {rootMargin: "400px"}) : null;

    async function loadMore() {
        if (!next || loading) return;
        loading = true;
        retry.hidden = true;
        observer?.unobserve(sentinel);
        status.textContent = uiText("正在加载更多关注…", "Loading more accounts…");
        try {
            const url = new URL(next, location.origin);
            url.searchParams.set("fragment", "1");
            const response = await fetch(url);
            if (!response.ok) throw new Error("could not load more");
            const html = new DOMParser().parseFromString(await response.text(), "text/html");
            const batch = html.querySelector("[data-following-cards]");
            if (!batch) throw new Error("missing follow cards");

            for (const card of Array.from(batch.children)) {
                const id = card.dataset.accountId;
                if (!id || loaded.has(id)) continue;
                loaded.add(id);
                cards.append(card);
            }
            next = batch.dataset.nextUrl;
            updateSelection();
            status.textContent = "";
            if (next && observer) observer.observe(sentinel);
            else retry.hidden = !next;
        } catch {
            status.textContent = uiText("加载失败。", "Loading failed.");
            retry.hidden = false;
        } finally {
            loading = false;
        }
    }

    retry.addEventListener("click", loadMore);
    if (next && observer) observer.observe(sentinel);
    else retry.hidden = !next;
})();
