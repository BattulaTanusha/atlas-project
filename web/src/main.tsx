import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClientProvider, QueryErrorResetBoundary } from "@tanstack/react-query";
import { ErrorBoundary } from "react-error-boundary";
import { BrowserRouter } from "react-router-dom";
import { AuthProvider } from "./auth/AuthContext";
import { queryClient } from "./api/queryClient";
import { AppRoutes } from "./router";
import "./styles.css";

const rootElement = document.getElementById("root");

if (!rootElement) {
  throw new Error("App root element #root was not found");
}

createRoot(rootElement).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <ErrorBoundary
            onReset={reset}
            fallbackRender={({ error, resetErrorBoundary }) => (
              <main className="mx-auto max-w-xl space-y-4 p-8">
                <h1 className="text-lg font-bold">Atlas could not load</h1>
                <p className="text-sm text-atlas-muted">
                  {error instanceof Error ? error.message : "An unexpected error occurred."}
                </p>
                <button
                  className="rounded-lg bg-atlas-primary px-4 py-2 text-sm font-semibold text-white"
                  onClick={resetErrorBoundary}
                  type="button"
                >
                  Try again
                </button>
              </main>
            )}
          >
            <BrowserRouter>
              <AuthProvider>
                <AppRoutes />
              </AuthProvider>
            </BrowserRouter>
          </ErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </QueryClientProvider>
  </StrictMode>,
);
