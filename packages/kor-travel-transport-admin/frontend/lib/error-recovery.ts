import { createErrorRecovery } from "@kor-travel/ui/error-recovery";

export { errorRecoveryMessage, isLikelyRecoverableNextRuntimeError } from "@kor-travel/ui/error-recovery";

export const errorRecovery = createErrorRecovery({
  storagePrefix: "kor-travel-transport:error-reload",
});
export const { errorReloadStorageKey } = errorRecovery;
