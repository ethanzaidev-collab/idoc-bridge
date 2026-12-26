sap.ui.define([
	"sap/ui/core/UIComponent",
	"sap/ui/model/json/JSONModel",
	"idocbridge/model/api"
], (UIComponent, JSONModel, api) => {
	"use strict";

	return UIComponent.extend("idocbridge.Component", {
		metadata: { manifest: "json", interfaces: ["sap.ui.core.IAsyncContentCreation"] },

		init(...args) {
			UIComponent.prototype.init.apply(this, args);
			this.setModel(new JSONModel({ signedIn: false, page: "deliveries", me: {} }), "app");
		},

		// The router starts only after somebody has signed in, so that no page asks for data without a token.
		async enter() {
			const app = this.getModel("app");
			app.setProperty("/me", await api.get("/api/me"));
			app.setProperty("/signedIn", true);
			if (!this._started) {
				this._started = true;
				this.getRouter().initialize();
			}
		},

		leave() {
			api.forget();
			// A new start instead of clearing every model by hand: nothing of what was shown is left in memory.
			window.location.reload();
		}
	});
});
