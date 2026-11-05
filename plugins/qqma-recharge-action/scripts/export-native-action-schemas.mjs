import { writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import {
  ACTION_PARAMETERS,
  ARSENAL_CATALOG_ACTION_PARAMETERS,
} from "../dist/tool-contract.js";

const outputPath = fileURLToPath(new URL(
  "../../../alyx_interaction_runtime/native_owner/action_schemas.json",
  import.meta.url,
));

const schemas = {
  qqma_recharge_dispatch: ACTION_PARAMETERS,
  arsenal_catalog_update_dispatch: ARSENAL_CATALOG_ACTION_PARAMETERS,
};

writeFileSync(outputPath, `${JSON.stringify(schemas, null, 2)}\n`, "utf8");
process.stdout.write(`${outputPath}\n`);
