const followingSelectAll = document.getElementById("following-select-all");
if (followingSelectAll) {
    const boxes = Array.from(document.querySelectorAll('input[form="following-batch"]'));
    followingSelectAll.addEventListener("change", () => {
        boxes.forEach(box => { box.checked = followingSelectAll.checked; });
    });
    boxes.forEach(box => box.addEventListener("change", () => {
        const checked = boxes.filter(item => item.checked).length;
        followingSelectAll.checked = checked === boxes.length;
        followingSelectAll.indeterminate = checked > 0 && checked < boxes.length;
    }));
}
