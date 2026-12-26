sap.ui.define([
	"idocbridge/controller/Base",
	"sap/ui/model/json/JSONModel"
], (Base, JSONModel) => {
	"use strict";

	return Base.extend("idocbridge.controller.Message", {
		onInit() {
			this.getView().setModel(new JSONModel({}), "ask");
			this.onRoute("message", async ({ id }) => {
				this.data().setData(await this.api.get(`/api/messages/${encodeURIComponent(id)}`));
			}, 3);
		},

		onBack() {
			this.open("deliveries");
		},

		onOpenRelated(event) {
			this.open("message", { id: event.getSource().getBindingContext("data").getProperty("id") });
		},

		onReplay() {
			this.ask("replay");
		},

		onClose() {
			this.ask("close");
		},

		async ask(action) {
			const name = action === "replay" ? "askReplay" : "askClose";
			this.getView().getModel("ask").setData({
				action,
				title: this.text(`${name}Title`),
				text: this.text(`${name}Text`),
				button: this.text(action === "replay" ? "sendAgain" : "closeMessage"),
				reason: ""
			});
			this._dialog ??= this.loadFragment({ name: "idocbridge.view.Decide" });
			(await this._dialog).open();
		},

		async onDecide() {
			const { action, reason } = this.getView().getModel("ask").getData();
			const { id, changes } = this.data().getData();
			(await this._dialog).close();
			try {
				await this.api.post(`/api/messages/${id}/${action}`, { changes, reason: reason.trim() });
				this.toast(action === "replay" ? "sentAgain" : "closed");
			} catch (error) {
				this.failed(error);
				return;
			}
			this.reload(true);
		},

		async onCancel() {
			(await this._dialog).close();
		},

		title(kind, number, delivery) {
			const what = { order: "Shipping order", confirmation: "Shipping confirmation", movement: "Goods movement", status: "Status record" }[kind] ?? "Message";
			const idoc = number ? `IDoc ${this.formatter.short(number)}` : "no IDoc yet";
			return `${what}${delivery ? ` for delivery ${this.formatter.delivery(delivery)}` : ""}, ${idoc}`;
		},

		state: (state) => ({ done: "Success", parked: "Error", dead: "Error", ready: "Information", working: "Information" }[state] ?? "None"),

		canChange: (state, mayChange) => Boolean(mayChange) && ["parked", "dead"].includes(state),

		waits: (state) => ["parked", "dead"].includes(state),

		kind: (kind) => ({ order: "Order", confirmation: "Confirmation", movement: "Goods movement" }[kind] ?? kind)
	});
});
