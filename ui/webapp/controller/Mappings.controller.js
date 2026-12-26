sap.ui.define([
	"idocbridge/controller/Base",
	"sap/ui/model/json/JSONModel"
], (Base, JSONModel) => {
	"use strict";

	const KINDS = { site: ["site"], warehouse: ["warehouse"], unit: ["unit", "factor"], movement: ["gm_code", "move_type"] };

	return Base.extend("idocbridge.controller.Mappings", {
		onInit() {
			this.getView().setModel(new JSONModel({ fields: [] }), "edit");
			this.onRoute("mappings", async () => {
				const rows = await this.api.get("/api/mappings");
				const names = { site: "Site", warehouse: "Warehouse", unit: "Unit", movement: "Movement" };
				this.data().setData({
					groups: Object.keys(KINDS).map((kind) => ({
						kind,
						title: this.text(`map${names[kind]}`),
						about: this.text(`map${names[kind]}Text`),
						from: this.text(kind === "movement" ? "mapReason" : "mapErp"),
						to: this.text(kind === "movement" ? "mapValueErp" : "mapValue"),
						rows: rows.filter((row) => row.kind === kind)
					}))
				});
			});
		},

		target(kind, target) {
			if (kind === "unit") {
				return this.text("showUnit", target.factor, target.unit);
			}
			return kind === "movement" ? this.text("showMovement", target.gm_code, target.move_type) : Object.values(target)[0];
		},

		onAdd(event) {
			const kind = event.getSource().getBindingContext("data").getProperty("kind");
			this.edit(kind, "", {}, 0);
		},

		onEdit(event) {
			const row = event.getSource().getBindingContext("data").getObject();
			this.edit(row.kind, row.source, row.target, row.version);
		},

		async edit(kind, source, target, version) {
			this.getView().getModel("edit").setData({
				kind,
				source,
				version,
				isNew: version === 0,
				title: this.text(version === 0 ? "mapAddTitle" : "mapEditTitle"),
				from: this.text(kind === "movement" ? "mapReason" : "mapErp"),
				reason: "",
				problem: "",
				fields: KINDS[kind].map((name) => ({ name, label: this.text(`field_${name}`), value: target[name] ?? "" }))
			});
			this._dialog ??= this.loadFragment({ name: "idocbridge.view.EditMapping" });
			(await this._dialog).open();
		},

		onSave() {
			const { fields } = this.getView().getModel("edit").getData();
			this.save(Object.fromEntries(fields.map(({ name, value }) => [name, value.trim()])), "mapSaved");
		},

		onDelete() {
			this.save(null, "mapDeleted");
		},

		async save(target, said) {
			const model = this.getView().getModel("edit");
			const { kind, source, version, reason } = model.getData();
			try {
				await this.api.put("/api/mappings", { kind, source: source.trim(), target, version, reason: reason.trim() });
			} catch (error) {
				model.setProperty("/problem", error.message);
				return;
			}
			(await this._dialog).close();
			this.toast(said);
			this.reload(true);
		},

		async onCancel() {
			(await this._dialog).close();
		}
	});
});
