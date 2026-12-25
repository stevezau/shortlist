import { useQueryClient } from "@tanstack/react-query";
import { Navigate, useSearchParams } from "react-router";

import { Logo } from "@/components/brand";
import { PlexPinButton } from "@/components/plex-pin-button";
import { ErrorState } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { apiErrorMessage } from "@/lib/api";
import { resolveArea } from "@/lib/auth";
import { queryKeys, useSession, useSetupState, useStartSsoLogin } from "@/lib/queries";

/** What the provider's redirect back can say, as `?sso=`. */
const SSO_OUTCOMES: Record<string, string> = {
  refused: "That account isn't connected to Shortlist. Sign in with Plex instead.",
  failed: "Single sign-on didn't work. Try again, or sign in with Plex.",
};

function SsoSignIn({ name }: { name: string | null }) {
  const [searchParams] = useSearchParams();
  const start = useStartSsoLogin();
  const message = start.isError
    ? apiErrorMessage(start.error, "Single sign-on didn't work. Try again, or sign in with Plex.")
    : SSO_OUTCOMES[searchParams.get("sso") ?? ""];

  return (
    <>
      {name && (
        <Button
          variant="outline"
          size="lg"
          className="h-auto min-h-10 w-full whitespace-normal py-2"
          loading={start.isPending}
          onClick={() => start.mutate()}
        >
          Sign in with {name}
        </Button>
      )}
      {message && (
        <p role="alert" className="text-sm text-destructive-text">
          {message}
        </p>
      )}
    </>
  );
}

/**
 * Only the server owner can sign in: with Plex, or with the single sign-on account they connected.
 * Either one leaves a session cookie, and refetching the session routes the owner onward.
 */
export function LoginPage() {
  const session = useSession();
  const authenticated = session.data?.authenticated ?? false;
  // Setup state is owner-only. Asking for it before sign-in 401s, and the visitor would sit
  // behind this very skeleton instead of seeing the button they came here to press.
  const setup = useSetupState({
    enabled: authenticated || !(session.data?.login_required ?? true),
  });
  const queryClient = useQueryClient();

  if (session.isPending || (authenticated && setup.isPending)) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <Skeleton className="h-64 w-full max-w-md" />
      </div>
    );
  }

  // `isLoadingError`, not `isError`: a failed background refresh keeps the answer it already has.
  if (session.isLoadingError) {
    return (
      <div className="mx-auto flex min-h-screen max-w-md items-center">
        <ErrorState
          error={session.error}
          onRetry={() => void session.refetch()}
        />
      </div>
    );
  }

  // Without an answer there is nothing to route on: guessing "not set up" would send the owner to the wizard.
  if (setup.isLoadingError) {
    return (
      <div className="mx-auto flex min-h-screen max-w-md items-center">
        <ErrorState error={setup.error} onRetry={() => void setup.refetch()} />
      </div>
    );
  }

  const completed = setup.data?.completed ?? false;
  const area = resolveArea(
    authenticated,
    completed,
    session.data?.login_required ?? true,
  );
  if (area !== "login") {
    return <Navigate to={area === "setup" ? "/setup" : "/"} replace />;
  }

  return (
    <main className="flex min-h-screen items-center justify-center px-4 py-10">
      <div className="w-full max-w-md motion-safe:animate-fade-in">
        <div className="mb-8 flex flex-col items-center text-center">
          <Logo size="lg" className="mb-4" />
          <h1 className="text-3xl font-semibold tracking-tight">Shortlist</h1>
          <p className="mt-2 max-w-xs text-sm text-muted-foreground">
            A Picked for You row for each person on your Plex server.
          </p>
        </div>

        <Card className="shadow-elevated">
          <CardHeader className="pb-4">
            <CardTitle className="text-base">Sign in</CardTitle>
            <CardDescription>
              Use the Plex account that owns this server
              {session.data?.sso_name ? ", or the single sign-on account you connected." : "."}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <PlexPinButton
              onLinked={() => {
                void queryClient.invalidateQueries({
                  queryKey: queryKeys.session,
                });
                void queryClient.invalidateQueries({
                  queryKey: queryKeys.setupState,
                });
              }}
            />
            <SsoSignIn name={session.data?.sso_name ?? null} />
          </CardContent>
        </Card>
      </div>
    </main>
  );
}
