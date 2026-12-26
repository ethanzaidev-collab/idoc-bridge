sap.ui.define([], () => {
	"use strict";

	const KEY = "idocbridge.token";

	// The token lives as long as the browser tab. It is sent as a header and never as a cookie, so another site cannot
	// make this browser use it.
	const api = {
		token: () => window.sessionStorage.getItem(KEY) ?? "",
		remember: (token) => window.sessionStorage.setItem(KEY, token),
		forget: () => window.sessionStorage.removeItem(KEY),

		async call(method, path, body) {
			const headers = { Authorization: `Bearer ${api.token()}` };
			if (body !== undefined) {
				headers["Content-Type"] = "application/json";
			}
			let response;
			try {
				response = await fetch(path, { method, headers, body: body && JSON.stringify(body) });
			} catch {
				throw Object.assign(new Error("The bridge does not answer. Is it running?"), { status: 0 });
			}
			const found = await response.json().catch(() => ({}));
			if (!response.ok) {
				throw Object.assign(new Error(found.error ?? `Answer ${response.status}`), { status: response.status });
			}
			return found;
		},

		get: (path) => api.call("GET", path),
		post: (path, body) => api.call("POST", path, body),
		put: (path, body) => api.call("PUT", path, body)
	};
	return api;
});
