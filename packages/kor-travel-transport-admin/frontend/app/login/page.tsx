import { LoginForm } from "@/components/login-form";
import { sanitizeLocalPath } from "@/lib/navigation";

/** 이미 로그인했으면 `proxy.ts`가 원래 가려던 화면으로 보낸다. */
export default async function LoginPage({ searchParams }: { searchParams: Promise<{ next?: string }> }) {
  return <LoginForm nextPath={sanitizeLocalPath((await searchParams).next)} />;
}
