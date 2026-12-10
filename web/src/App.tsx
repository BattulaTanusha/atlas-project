import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "./auth/AuthContext";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  Icon,
  Modal,
  Skeleton,
} from "./components";
import { DocumentsPanel } from "./components/DocumentsPanel";

function App() {
  const [dialogOpen, setDialogOpen] = useState(false);
  const navigate = useNavigate();
  const { token, signOut } = useAuth();
  const today = new Intl.DateTimeFormat("en-US", {
    weekday: "long",
    month: "long",
    day: "numeric",
  })
    .format(new Date())
    .toUpperCase();

  return (
    <div className="min-h-screen bg-atlas-canvas text-atlas-ink">
      <aside className="fixed inset-y-0 left-0 z-20 hidden w-64 flex-col bg-atlas-sidebar px-4 py-6 text-white lg:flex">
        <Link
          aria-label="Atlas Copilot home"
          className="mb-10 flex items-center gap-3 px-2"
          to="/"
        >
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-atlas-primary text-white">
            <Icon name="sparkles" size={20} />
          </span>
          <span className="text-base font-bold tracking-tight">
            atlas<span className="font-medium text-atlas-sidebar-muted">.</span>
          </span>
          <Badge className="ml-auto !bg-white/10 !text-atlas-sidebar-muted">
            BETA
          </Badge>
        </Link>

        <Button
          className="mb-7 w-full"
          onClick={() => setDialogOpen(true)}
          size="md"
          variant="primary"
        >
          <Icon name="plus" size={16} />
          New conversation
        </Button>

        <nav aria-label="Main navigation" className="space-y-1">
          <Link
            aria-current="page"
            className="flex items-center gap-3 rounded-xl bg-white/10 px-3 py-2.5 text-sm font-semibold text-white"
            to="/"
          >
            <Icon name="grid" size={17} />
            Overview
          </Link>
          <Link
            className="flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium text-atlas-sidebar-muted transition hover:bg-white/5 hover:text-white"
            to="/documents?kind=ticket"
          >
            <Icon name="inbox" size={17} />
            Support tickets
            <span className="ml-auto rounded-md bg-white/10 px-1.5 py-0.5 text-[10px]">
              12
            </span>
          </Link>
          <Link
            className="flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium text-atlas-sidebar-muted transition hover:bg-white/5 hover:text-white"
            to="/documents?kind=document"
          >
            <Icon name="book" size={17} />
            Knowledge base
          </Link>
        </nav>

        <div className="mt-10 px-3 text-[10px] font-bold uppercase tracking-[0.16em] text-atlas-sidebar-muted/70">
          Recent conversations
        </div>
        <div className="mt-3 space-y-1">
          <Link
            className="block truncate rounded-lg px-3 py-2 text-xs text-atlas-sidebar-muted transition hover:bg-white/5 hover:text-white"
            to="/chat"
          >
            Login issues after SSO update
          </Link>
          <Link
            className="block truncate rounded-lg px-3 py-2 text-xs text-atlas-sidebar-muted transition hover:bg-white/5 hover:text-white"
            to="/chat"
          >
            Refund request policy
          </Link>
          <Link
            className="block truncate rounded-lg px-3 py-2 text-xs text-atlas-sidebar-muted transition hover:bg-white/5 hover:text-white"
            to="/chat"
          >
            Shipping delay escalation
          </Link>
        </div>

        <div className="mt-auto rounded-2xl border border-white/10 bg-white/5 p-4">
          <div className="flex items-center gap-2 text-xs font-semibold">
            <Icon name="shield" size={15} className="text-atlas-primary" />
            Your data is protected
          </div>
          <p className="mt-2 text-[11px] leading-5 text-atlas-sidebar-muted">
            Atlas follows your team&apos;s security and access policies.
          </p>
        </div>
        <button
          aria-label={token ? "Sign out" : "Sign in"}
          className="mt-5 flex items-center gap-3 rounded-xl px-2 py-2 text-left transition hover:bg-white/5"
          onClick={() => {
            if (token) {
              signOut();
            } else {
              navigate("/login");
            }
          }}
          type="button"
        >
          <span className="flex h-8 w-8 items-center justify-center rounded-full bg-[#d7d0ff] text-xs font-bold text-[#4c3db3]">
            AC
          </span>
          <span className="min-w-0 flex-1">
            <span className="block truncate text-xs font-semibold">
              {token ? "Alex Carter" : "Sign in"}
            </span>
            <span className="mt-0.5 block text-[10px] text-atlas-sidebar-muted">
              Support team
            </span>
          </span>
          <Icon
            name="chevron-down"
            size={15}
            className="text-atlas-sidebar-muted"
          />
        </button>
      </aside>

      <a
        className="sr-only z-50 rounded-lg bg-white p-3 text-atlas-primary focus:not-sr-only focus:fixed focus:left-4 focus:top-4"
        href="#main-content"
      >
        Skip to content
      </a>
      <main className="min-h-screen lg:ml-64" id="main-content">
        <header className="flex h-[72px] items-center justify-between border-b border-atlas-line bg-white/80 px-5 backdrop-blur sm:px-8">
          <div className="flex items-center gap-3">
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-atlas-primary text-white lg:hidden">
              <Icon name="sparkles" size={17} />
            </span>
            <span className="text-xs font-medium text-atlas-muted">
              Workspace
              <span className="mx-2 text-atlas-line">/</span>
              <span className="font-semibold text-atlas-ink">Overview</span>
            </span>
          </div>
          <div className="flex items-center gap-2 sm:gap-3">
            <Button
              aria-label="Search"
              className="hidden sm:inline-flex"
              size="sm"
              variant="secondary"
            >
              <Icon name="search" size={15} />
              Search
              <kbd className="ml-3 rounded border border-atlas-line px-1.5 py-0.5 text-[10px] font-medium text-atlas-muted">
                /
              </kbd>
            </Button>
            <Link
              aria-label="Open Atlas chat"
              className="rounded-xl p-2.5 text-atlas-muted transition hover:bg-atlas-canvas hover:text-atlas-ink"
              to="/chat"
            >
              <Icon name="message" />
            </Link>
            <span className="flex h-8 w-8 items-center justify-center rounded-full bg-[#d7d0ff] text-[10px] font-bold text-[#4c3db3] sm:hidden">
              AC
            </span>
          </div>
        </header>

        <div className="mx-auto max-w-[1440px] px-5 py-8 sm:px-8 sm:py-10">
          <section
            className="mb-8 flex flex-col justify-between gap-5 sm:flex-row sm:items-end"
            id="overview"
          >
            <div>
              <div className="mb-2 flex items-center gap-2">
                <p className="text-xs font-semibold text-atlas-primary">
                  {today}
                </p>
                <span className="h-1 w-1 rounded-full bg-atlas-muted/50" />
                <p className="text-xs text-atlas-muted">Your daily overview</p>
              </div>
              <h1 className="text-2xl font-bold tracking-tight sm:text-[30px]">
                Good morning, Alex <span aria-hidden="true">✦</span>
              </h1>
              <p className="mt-2 text-sm text-atlas-muted">
                Here&apos;s what&apos;s happening across your support team.
              </p>
            </div>
            <Button onClick={() => setDialogOpen(true)} size="sm">
              <Icon name="plus" size={15} />
              Start a conversation
            </Button>
          </section>

          <section
            aria-label="Support summary"
            className="mb-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-4"
          >
            <Card>
              <div className="flex items-start justify-between">
                <div>
                  <p className="text-xs font-medium text-atlas-muted">
                    Open tickets
                  </p>
                  <p className="mt-3 text-2xl font-bold tracking-tight">128</p>
                </div>
                <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-atlas-primary-soft text-atlas-primary">
                  <Icon name="inbox" size={17} />
                </span>
              </div>
              <p className="mt-3 text-[11px] text-atlas-muted">
                <span className="font-bold text-atlas-green">↓ 8%</span> from
                last week
              </p>
            </Card>
            <Card>
              <div className="flex items-start justify-between">
                <div>
                  <p className="text-xs font-medium text-atlas-muted">
                    Needs attention
                  </p>
                  <p className="mt-3 text-2xl font-bold tracking-tight">12</p>
                </div>
                <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-atlas-rose text-atlas-red">
                  <Icon name="clock" size={17} />
                </span>
              </div>
              <p className="mt-3 text-[11px] text-atlas-muted">
                <span className="font-bold text-atlas-red">3 urgent</span> past
                SLA
              </p>
            </Card>
            <Card>
              <div className="flex items-start justify-between">
                <div>
                  <p className="text-xs font-medium text-atlas-muted">
                    Avg. response time
                  </p>
                  <p className="mt-3 text-2xl font-bold tracking-tight">
                    2.4<span className="ml-1 text-base font-semibold">hrs</span>
                  </p>
                </div>
                <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-atlas-mint text-atlas-green">
                  <Icon name="message" size={17} />
                </span>
              </div>
              <p className="mt-3 text-[11px] text-atlas-muted">
                <span className="font-bold text-atlas-green">↓ 12%</span> this
                month
              </p>
            </Card>
            <Card>
              <div className="flex items-start justify-between">
                <div>
                  <p className="text-xs font-medium text-atlas-muted">
                    Resolved today
                  </p>
                  <p className="mt-3 text-2xl font-bold tracking-tight">34</p>
                </div>
                <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-atlas-amber text-atlas-orange">
                  <Icon name="check" size={17} />
                </span>
              </div>
              <p className="mt-3 text-[11px] text-atlas-muted">
                <span className="font-bold text-atlas-green">On track</span> for
                daily goal
              </p>
            </Card>
          </section>

          <section className="grid items-start gap-6 xl:grid-cols-[minmax(0,1.55fr)_minmax(340px,0.9fr)]">
            <Card
              className="overflow-hidden"
              title="Ask Atlas"
              description="Get answers from your support knowledge and ticket history."
              action={
                <Badge dot variant="primary">
                  Live stream
                </Badge>
              }
            >
              <div className="space-y-4">
                <p className="text-sm leading-6 text-atlas-muted">
                  Ask a question and follow the answer as Atlas streams it.
                </p>
                <Link
                  className="inline-flex min-h-10 items-center gap-2 rounded-xl bg-atlas-primary px-4 py-2 text-sm font-semibold text-white transition hover:bg-atlas-primary-hover focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-atlas-primary"
                  to="/chat"
                >
                  Open Atlas chat <Icon name="arrow-right" size={15} />
                </Link>
              </div>
            </Card>

            <Card
              id="tickets"
              title="Recent tickets"
              description="A quick look at the latest activity."
              action={
                <Link
                  className="flex items-center gap-1 text-xs font-semibold text-atlas-primary hover:text-atlas-primary-hover"
                  to="/documents?kind=ticket"
                >
                  View all <Icon name="arrow-right" size={14} />
                </Link>
              }
            >
              <DocumentsPanel />
            </Card>
          </section>

          <section
            aria-label="Knowledge base preview"
            className="mt-6 grid gap-6 xl:grid-cols-2"
            id="knowledge"
          >
            <Card
              title="Knowledge base"
              description="Your team&apos;s go-to answers, all in one place."
              action={
                <Link
                  className="inline-flex items-center gap-1 text-xs font-semibold text-atlas-primary hover:text-atlas-primary-hover focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-atlas-primary"
                  to="/documents?kind=document"
                >
                  Browse articles <Icon name="arrow-right" size={14} />
                </Link>
              }
            >
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="rounded-xl bg-atlas-canvas p-4">
                  <div className="mb-3 flex h-8 w-8 items-center justify-center rounded-lg bg-white text-atlas-primary shadow-sm">
                    <Icon name="book" size={16} />
                  </div>
                  <p className="text-xs font-bold">Account &amp; access</p>
                  <p className="mt-1 text-[11px] text-atlas-muted">
                    24 helpful articles
                  </p>
                </div>
                <div className="rounded-xl bg-atlas-canvas p-4">
                  <div className="mb-3 flex h-8 w-8 items-center justify-center rounded-lg bg-white text-atlas-green shadow-sm">
                    <Icon name="shield" size={16} />
                  </div>
                  <p className="text-xs font-bold">Policies &amp; billing</p>
                  <p className="mt-1 text-[11px] text-atlas-muted">
                    18 helpful articles
                  </p>
                </div>
              </div>
            </Card>
            <Card
              title="Activity snapshot"
              description="A little momentum from your team."
              action={
                <Badge variant="primary">
                  <Icon name="clock" size={12} />
                  This week
                </Badge>
              }
            >
              <div className="flex items-end justify-between gap-4">
                <div>
                  <p className="text-3xl font-bold tracking-tight">86%</p>
                  <p className="mt-1 text-xs text-atlas-muted">
                    tickets resolved within SLA
                  </p>
                </div>
                <div className="flex h-16 items-end gap-1.5" aria-hidden="true">
                  {[34, 52, 43, 68, 51, 82, 64, 92, 70, 100, 79, 88].map(
                    (height, index) => (
                      <span
                        className={`w-2 rounded-t-sm ${index === 9 ? "bg-atlas-primary" : "bg-atlas-primary/20"}`}
                        key={index}
                        style={{ height: `${height}%` }}
                      />
                    ),
                  )}
                </div>
              </div>
            </Card>
          </section>

          <section className="sr-only" aria-label="Loading state preview">
            <EmptyState
              description="Try adjusting your filters to find what you need."
              title="Nothing here yet"
            />
            <Skeleton lines={2} />
          </section>
        </div>
      </main>

      <Modal
        description="Start a fresh workspace for your next support question."
        onClose={() => setDialogOpen(false)}
        open={dialogOpen}
        title="New conversation"
      >
        <EmptyState
          action={
            <Button
              onClick={() => {
                setDialogOpen(false);
                navigate("/chat");
              }}
            >
              Ask Atlas <Icon name="arrow-right" size={15} />
            </Button>
          }
          description="Ask a question, explore your knowledge base, or get a quick summary of a ticket."
          icon={<Icon name="sparkles" size={21} />}
          title="What can Atlas help with?"
        />
      </Modal>
    </div>
  );
}

export default App;
