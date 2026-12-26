sap.ui.define(["sap/ui/core/format/DateFormat"], (DateFormat) => {
	"use strict";

	const time = DateFormat.getDateTimeInstance({ pattern: "HH:mm:ss" });
	const day = DateFormat.getDateTimeInstance({ pattern: "d MMM, HH:mm:ss" });

	return {
		moment(seconds) {
			if (!seconds) {
				return "";
			}
			const date = new Date(seconds * 1000);
			return (date.toDateString() === new Date().toDateString() ? time : day).format(date);
		},

		// 0000080001 is how the ERP stores it; nobody says it that way.
		short: (number) => String(number ?? "").replace(/^0+(?=.)/, ""),

		// "80001" from ERPCLNT800-0000080001
		delivery: (reference) => String(reference ?? "").replace(/^[^-]+-0*(?=.)/, ""),

		status: (code, text) => (code ? `${code} ${text}` : ""),

		fill: (text, value) => String(text).replace("{0}", value ?? ""),

		values(json) {
			if (!json) {
				return "";
			}
			const found = JSON.parse(json);
			return Object.entries(found).filter(([, value]) => value !== "").map(([name, value]) => `${name} ${value}`).join(", ");
		}
	};
});
