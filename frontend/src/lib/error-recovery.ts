import { createErrorRecovery } from "@kor-travel/ui/error-recovery";

export const errorRecovery = createErrorRecovery({ storagePrefix: "parking-radar:error-reload", fallbackPath: "/" });
