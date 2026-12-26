sap.ui.define([
	"sap/ui/core/mvc/Controller",
	"sap/ui/model/json/JSONModel",
	"sap/m/MessageToast",
	"idocbridge/model/api",
	"idocbridge/model/formatter"
], (Controller, JSONModel, MessageToast, api, formatter) => {
	"use strict";

	/** What all pages share: loading data when they are opened, texts, and what to do when a request fails. */
	return Controller.extend("idocbridge.controller.Base", {
		formatter,

		/** Calls `load(arguments of the route)` whenever the route is matched, and every `seconds` while it is shown. */
		onRoute(name, load, seconds) {
			this.getView().setModel(new JSONModel(), "data");
			const router = this.getOwnerComponent().getRouter();
			router.getRoute(name).attachPatternMatched((event) => {
				this._arguments = event.getParameter("arguments");
				this.app().setProperty("/page", name);
				this._load = load;
				this.reload();
			});
			if (seconds) {
				this._timer = window.setInterval(() => {
					if (this.app().getProperty("/page") === name && !document.hidden) {
						this.reload(true);
					}
				}, seconds * 1000);
			}
		},

		onExit() {
			window.clearInterval(this._timer);
		},

		async reload(quiet) {
			const view = this.getView();
			view.setBusy(!quiet);
			try {
				await this._load(this._arguments);
				this.app().setProperty("/problem", "");
			} catch (error) {
				this.failed(error);
			} finally {
				view.setBusy(false);
			}
		},

		failed(error) {
			if (error.status === 401) {
				this.getOwnerComponent().leave();
			} else {
				this.app().setProperty("/problem", error.message);
			}
		},

		app() {
			return this.getOwnerComponent().getModel("app");
		},

		data() {
			return this.getView().getModel("data");
		},

		text(key, ...values) {
			return this.getOwnerComponent().getModel("i18n").getResourceBundle().getText(key, values);
		},

		toast(key) {
			MessageToast.show(this.text(key));
		},

		open(route, parameters) {
			this.getOwnerComponent().getRouter().navTo(route, parameters);
		},

		onOpenMessage(event) {
			const id = event.getSource().data("message") ?? event.getSource().getBindingContext("data").getProperty("message");
			this.open("message", { id });
		},

		api
	});
});
