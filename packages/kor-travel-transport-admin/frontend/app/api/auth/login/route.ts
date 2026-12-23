import { createAdminLoginHandler, verifyConfiguredPassword } from "@kor-travel/ui/admin-auth";
import { createAdminLoginLimit } from "@kor-travel/ui/admin-login-limit";

import { adminAuth } from "@/lib/admin-auth";
import { sanitizeLocalPath } from "@/lib/navigation";
import { adminPasswordRotation, MAX_ITERATIONS } from "@/lib/password-rotation";
import { configuredPassword, SESSION_AUDIENCE } from "@/lib/session";

export const runtime = "nodejs";

export const POST = createAdminLoginHandler({
  ...adminAuth,
  limit: createAdminLoginLimit({ key: SESSION_AUDIENCE }),
  sanitizeNext: sanitizeLocalPath,
  verifyPassword: password => process.env.TRANSPORT_UI_PASSWORD_DB !== undefined
    ? adminPasswordRotation().verify(password)
    : verifyConfiguredPassword(password, configuredPassword(), MAX_ITERATIONS),
});
