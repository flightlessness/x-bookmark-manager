function uiText(chinese, english) {
    return document.documentElement.lang === "en" ? english : chinese;
}

(() => {
    const key = "x-bookmark-theme";
    const root = document.documentElement;
    try {
        const saved = localStorage.getItem(key);
        if (saved === "light" || saved === "dark") root.dataset.theme = saved;
    } catch {
        // Keep the system theme when browser storage is unavailable.
    }

    document.addEventListener("DOMContentLoaded", () => {
        const select = document.getElementById("bookmark-theme");
        if (!select) return;
        select.value = root.dataset.theme || "system";
        select.addEventListener("change", () => {
            if (select.value === "system") delete root.dataset.theme;
            else root.dataset.theme = select.value;
            try {
                localStorage.setItem(key, select.value);
            } catch {
                // The current page still reflects the selected theme.
            }
        });
    });
})();
