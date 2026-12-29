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
                mode: "same-origin",
                referrerPolicy: "same-origin",
                redirect: "error",
                body: JSON.stringify({token}),
            });
            const session = await response.json();
            if (response.ok && session?.success === true && session.csrf_token) {
                location.replace("/");
                return;
            }
            message.textContent = response.status === 401
                ? "Invalid launch token. Re-open EDID Wizard from your application menu, or paste the token from your current terminal launch link."
                : "Could not sign in. Reload this page or re-launch EDID Wizard.";
        } catch {
            message.textContent = "The local EDID Wizard server is not responding. Start EDID Wizard again.";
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
