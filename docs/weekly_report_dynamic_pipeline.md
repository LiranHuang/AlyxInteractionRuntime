# Weekly Report Dynamic Pipeline

Owner: `qq_agent_service/skills/weekly_legion_report.py`

Status: active design contract

## Main Path

1. `QQAgent weekly_report` receives weekly report commands from an enabled QQ group.
2. `QQAgent weekly_report` resolves submitted screenshots into structured progress facts.
3. `QQAgent weekly_report` submits one QQMA weekly report session with:
   - week id and target group ids;
   - structured subgroup progress facts;
   - group memory window for the previous week;
   - content schema path;
   - visual asset contract path.
4. QQMA uses tools to collect weekly topics, user portraits, high-energy quotes, and group-memory evidence.
5. QQMA returns strict JSON matching `qq_agent_service/assets/weekly_report_plugin/weekly_report_content_schema.json`.
6. QQAgent renders the final long image with the dynamic layout contract in `qq_agent_service/assets/weekly_report_plugin/layout_contract.json`.
7. QQAgent sends the assembled image to the configured main group.

## Responsibilities

`QQAgent` owns deterministic facts and final rendering:

- screenshot intake and validation;
- subgroup progress and contribution facts;
- image asset loading;
- dynamic layout calculation;
- text wrapping and clipping;
- chart/bar drawing;
- final image send.

`QQMA` owns semantic weekly content:

- previous-week topic mining;
- member portrait candidates;
- high-energy quote selection;
- Alyx commentary;
- confidence and evidence notes;
- fresh Alyx illustration prompt fields.

`image2` owns visual material only:

- reusable stickers, bubbles, panels, tapes, section headers;
- fresh weekly Alyx illustration;
- style reference assets.

## Rejected Paths

- Do not use one fixed slot template for all reports.
- Do not ask image2 to render final dynamic text, numbers, rankings, or chart bars.
- Do not let QQMA return only final prose when the renderer needs structured sections.
- Do not make QQMA the final image sender.

## Renderer Rule

The renderer must measure content first, then allocate sections. A section may grow, shrink, or be omitted according to JSON content count. The final canvas height is derived from rendered sections plus margins, not from a fixed background image.
