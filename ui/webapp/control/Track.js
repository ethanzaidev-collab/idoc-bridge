sap.ui.define(["sap/ui/core/Control"], (Control) => {
	"use strict";

	const SAID = { done: "done", moving: "under way", stuck: "stuck", ahead: "not yet" };

	/**
	 * The way of one message, drawn as a line with a station for every system it has to reach. The line is solid as far
	 * as the message has come, and it breaks where the message is stuck.
	 */
	return Control.extend("idocbridge.control.Track", {
		metadata: {
			properties: {
				// [{ name, state: done | moving | stuck | ahead, note }]
				stops: { type: "object[]", defaultValue: [] }
			}
		},

		renderer: {
			apiVersion: 2,
			render(rm, track) {
				rm.openStart("ol", track).class("track").openEnd();
				(track.getStops() ?? []).forEach((stop) => {
					const state = stop.state in SAID ? stop.state : "ahead";
					rm.openStart("li").class("stop").class(`stop-${state}`).openEnd();
					rm.openStart("span").class("stop-mark").attr("aria-hidden", "true").openEnd().close("span");
					rm.openStart("span").class("stop-name").openEnd().text(stop.name).close("span");
					rm.openStart("span").class("sapUiPseudoInvisibleText").openEnd().text(`: ${SAID[state]}. `).close("span");
					rm.close("li");
				});
				rm.close("ol");
			}
		}
	});
});
