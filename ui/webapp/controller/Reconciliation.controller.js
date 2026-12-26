sap.ui.define([
	"idocbridge/controller/Base",
	"sap/ui/model/Filter",
	"sap/ui/model/FilterOperator"
], (Base, Filter, FilterOperator) => {
	"use strict";

	return Base.extend("idocbridge.controller.Reconciliation", {
		onInit() {
			this.onRoute("reconciliation", async () => {
				this.data().setData(await this.api.get("/api/reconciliation"));
				this.filter();
			});
		},

		onCompare() {
			this.reload();
		},

		filter() {
			const only = this.byId("only").getState();
			this.byId("lines").getBinding("items").filter(only ? [new Filter("fine", FilterOperator.EQ, false)] : []);
		},

		summary(differences, lines) {
			const all = lines?.length ?? 0;
			return differences ? this.text("reconcileDiffer", differences, all) : this.text("reconcileFine", all);
		},

		at(seconds) {
			return this.text("reconcileAt", this.formatter.moment(seconds));
		},

		highlight: (fine, moving) => (fine ? "None" : moving ? "Information" : "Error"),

		state: (fine, moving) => (fine ? "None" : moving ? "Information" : "Error"),

		reference(kind, reference) {
			return kind === "delivery" ? this.formatter.delivery(reference) : reference;
		},

		/** A dash where a side has nothing, so that an empty cell is not taken for one that failed to load. */
		quantity: (quantity) => (quantity === "" ? "–" : quantity),

		onOpen(event) {
			const [id] = event.getSource().getBindingContext("data").getProperty("messages");
			this.open("message", { id });
		}
	});
});
