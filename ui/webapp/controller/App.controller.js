sap.ui.define(["idocbridge/controller/Base"], (Base) => {
	"use strict";

	return Base.extend("idocbridge.controller.App", {
		onInit() {
			if (this.api.token()) {
				this.getOwnerComponent().enter().catch(() => this.api.forget());
			}
		},

		async onSignIn() {
			const input = this.byId("token");
			this.api.remember(input.getValue().trim());
			input.setValue("");
			try {
				await this.getOwnerComponent().enter();
				input.setValueState("None");
			} catch (error) {
				this.api.forget();
				input.setValueState("Error").setValueStateText(error.status ? this.text("signInWrong") : error.message);
				input.focus();
			}
		},

		onSignOut() {
			this.getOwnerComponent().leave();
		},

		onNavigate(event) {
			this.open(event.getParameter("key"));
		},

		onDismiss() {
			this.app().setProperty("/problem", "");
		},

		page: (name) => (name === "message" ? "deliveries" : name),

		role(text, name, role) {
			return name ? String(text).replace("{0}", name).replace("{1}", role) : "";
		}
	});
});
