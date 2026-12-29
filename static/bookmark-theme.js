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

    const applyTheme = value => {
        if (value === "system") delete root.dataset.theme;
        else root.dataset.theme = value;
        try {
            localStorage.setItem(key, value);
        } catch {
            // The current page still reflects the selected theme.
        }
        const menu = document.getElementById("bookmark-theme");
        if (!menu) return;
        for (const button of menu.querySelectorAll("[data-theme-choice]")) {
            button.setAttribute("aria-pressed", button.dataset.themeChoice === value ? "true" : "false");
        }
    };

    document.addEventListener("DOMContentLoaded", () => {
        const menu = document.getElementById("bookmark-theme");
        if (!menu) return;
        applyTheme(root.dataset.theme || "system");
        menu.addEventListener("click", event => {
            const button = event.target.closest("[data-theme-choice]");
            if (!button) return;
            applyTheme(button.dataset.themeChoice);
            menu.open = false;
        });
        document.addEventListener("click", event => {
            if (!menu.open || menu.contains(event.target)) return;
            menu.open = false;
        });
        document.addEventListener("keydown", event => {
            if (event.key === "Escape") menu.open = false;
        });
    });
})();
