(() => {
    "use strict";
    const form = document.getElementById("login");
    const input = document.getElementById("token");
    const button = form.querySelector("button");
    const message = document.getElementById("message");

    async function signIn(token) {
        if (button.disabled) return;
        input.value = "";
        button.disabled = true;
        message.textContent = "Opening the local editor…";
        try {
            const response = await fetch("/api/login", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": document.querySelector('meta[name="csrf-token"]').content,
                },
                credentials: "same-origin",
                redirect: "error",
                body: JSON.stringify({token}),
            });
            const session = await response.json();
            if (response.ok && session?.success === true && session.csrf_token) {
                location.replace("/");
                return;
            }
            message.textContent = response.status === 401
                ? "Use the token from the latest launch link."
                : "Refresh this page and try the latest launch link again.";
        } catch {
            message.textContent = "The local editor is unreachable. Check that it is running.";
        }
        button.disabled = false;
        input.focus();
    }

    function exchange() {
        if (!location.hash) return;
        const values = new URLSearchParams(location.hash.slice(1)).getAll("token");
        history.replaceState(null, "", "/");
        if (values.length === 1 && values[0]) signIn(values[0]);
    }

    form.addEventListener("submit", event => {
        event.preventDefault();
        signIn(input.value);
    });
    window.addEventListener("hashchange", exchange);
    exchange();
})();
