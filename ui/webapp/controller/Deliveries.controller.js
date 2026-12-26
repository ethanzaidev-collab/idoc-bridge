sap.ui.define([
	"idocbridge/controller/Base",
	"sap/ui/model/Filter",
	"sap/ui/model/FilterOperator"
], (Base, Filter, FilterOperator) => {
	"use strict";

	return Base.extend("idocbridge.controller.Deliveries", {
		onInit() {
			this.onRoute("deliveries", async () => {
				this.data().setData(await this.api.get("/api/overview"));
				this.filter();
			}, 3);
		},

		filter() {
			const group = this.byId("group").getSelectedKey();
			const binding = this.byId("lines").getBinding("items");
			binding.filter(group === "all" ? [] : [new Filter("group", FilterOperator.EQ, group)]);
			this.byId("lines").setNoDataText(this.text({ attention: "noneAttention", moving: "noneMoving" }[group] ?? "noneAll"));
		},

		onOpenStatus() {
			this.open("message", { id: this.data().getProperty("/status_undelivered/first") });
		},

		highlight: (group) => ({ attention: "Error", moving: "Information" }[group] ?? "None"),

		label: (name, number) => `${name}  ${number ?? 0}`,

		sum: (counts) => Object.values(counts ?? {}).reduce((sum, number) => sum + number, 0)
	});
});
