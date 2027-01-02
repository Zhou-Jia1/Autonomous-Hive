import type { Persistence } from "../core/db.ts";
import { createRuntime, registerUiDriver } from "../core/runtime.ts";
import { iframeUiDriver } from "../pages/ai/uiDriver.ts";

// This module is exclusively imported after selecting a demo identity.
registerUiDriver(iframeUiDriver);

export function createBrowserDemo(persistence: Persistence) {
  return createRuntime({ persistence });
}
