sap.ui.define(["sap/ui/core/Control"], (Control) => {
	"use strict";

	/**
	 * Text from outside with line numbers: an IDoc, a request, a refused file. Every character is written with
	 * RenderManager.text, which escapes it, so nothing in it can become part of the page.
	 */
	return Control.extend("idocbridge.control.Source", {
		metadata: {
			properties: {
				text: { type: "string", defaultValue: "" },
				label: { type: "string", defaultValue: "" },
				// Lines that something is wrong with, counted from 1
				marked: { type: "int[]", defaultValue: [] }
			}
		},

		onAfterRendering() {
			const box = this.getDomRef();
			const first = box.querySelector(".source-marked");
			if (first) {
				box.scrollTop = first.offsetTop - box.offsetTop - box.clientHeight / 2;
			}
		},

		renderer: {
			apiVersion: 2,
			render(rm, source) {
				const marked = new Set(source.getMarked() ?? []);
				rm.openStart("div", source).class("source").attr("tabindex", "0");
				rm.accessibilityState(source, { role: "region", label: source.getLabel() });
				rm.openEnd();
				rm.openStart("ol").openEnd();
				source.getText().replace(/\r?\n$/, "").split(/\r?\n/).forEach((line, index) => {
					rm.openStart("li");
					if (marked.has(index + 1)) {
						rm.class("source-marked");
					}
					rm.openEnd().text(line).close("li");
				});
				rm.close("ol").close("div");
			}
		}
	});
});
