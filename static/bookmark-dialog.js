const bookmarkDialog = document.getElementById("bookmark-dialog");
const dialogTitle = document.getElementById("bookmark-dialog-title");
const dialogMessage = document.getElementById("bookmark-dialog-message");
const dialogCancel = bookmarkDialog.querySelector('button[value="cancel"]');
const dialogConfirm = bookmarkDialog.querySelector('button[value="confirm"]');
const confirmedForms = new WeakSet();
let bookmarkFormSubmitting = false;
let bookmarkDialogPending = false;

function showBookmarkDialog(message, confirmation = true) {
    if (bookmarkDialogPending) return Promise.resolve(false);
    bookmarkDialogPending = true;
    dialogTitle.textContent = confirmation ? uiText("确认操作", "Confirm action") : uiText("提示", "Notice");
    dialogMessage.textContent = message;
    dialogCancel.hidden = !confirmation;
    bookmarkDialog.returnValue = "";
    return new Promise(resolve => {
        bookmarkDialog.addEventListener("close", () => {
            bookmarkDialogPending = false;
            resolve(bookmarkDialog.returnValue === "confirm");
        }, {once: true});
        bookmarkDialog.showModal();
        (confirmation ? dialogCancel : dialogConfirm).focus();
    });
}

document.addEventListener("submit", async event => {
    if (event.defaultPrevented) return;
    const form = event.target;
    const submitter = event.submitter;
    const message = submitter?.dataset.confirm || form.dataset.confirm;
    if (!message) return;
    if (confirmedForms.delete(form)) {
        bookmarkFormSubmitting = true;
        return;
    }

    event.preventDefault();
    if (bookmarkFormSubmitting || !await showBookmarkDialog(message)) return;
    confirmedForms.add(form);
    form.requestSubmit(submitter || undefined);
    confirmedForms.delete(form);
});

document.querySelectorAll('form[data-confirm] button[type="submit"], button[data-confirm]').forEach(button => {
    button.disabled = false;
});
