(() => {
    "use strict";
    if (!location.hash) return;
    const values = new URLSearchParams(location.hash.slice(1)).getAll("token");
    if (values.length === 1 && values[0].trim()) {
        document.documentElement.classList.add("auto-signin");
    }
})();
