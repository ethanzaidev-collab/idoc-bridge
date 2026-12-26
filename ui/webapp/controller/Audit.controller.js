sap.ui.define(["idocbridge/controller/Base"], (Base) => {
	"use strict";

	return Base.extend("idocbridge.controller.Audit", {
		onInit() {
			this.onRoute("audit", async () => {
				this.data().setData({ entries: await this.api.get("/api/audit") });
			});
		}
	});
});
