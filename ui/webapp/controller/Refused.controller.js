sap.ui.define(["idocbridge/controller/Base"], (Base) => {
	"use strict";

	return Base.extend("idocbridge.controller.Refused", {
		onInit() {
			this.onRoute("refused", async () => {
				const files = await this.api.get("/api/refused");
				this.data().setData({
					files: files.map((file) => ({
						...file,
						lines: file.problems.map(({ where }) => Number(/^(?:line|record) (\d+)/.exec(where)?.[1]))
					}))
				});
			});
		},

		received(at, last, seen) {
			const { moment } = this.formatter;
			return seen > 1 ? this.text("seen", seen, moment(last)) : this.text("seenOnce", moment(at));
		}
	});
});
