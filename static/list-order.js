document.querySelectorAll("[data-reverse-list]").forEach(button => {
    const list = document.getElementById(button.getAttribute("aria-controls"));
    if (!list || list.children.length < 2) return;

    button.hidden = false;
    let reversed = false;
    button.addEventListener("click", () => {
        list.append(...Array.from(list.children).reverse());
        reversed = !reversed;
        button.textContent = reversed ? "恢复默认顺序" : "倒序";
    });
});
