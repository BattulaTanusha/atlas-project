# Atlas Copilot web client

The Day 6 client lives in `web/` as a standalone Vite, React, and TypeScript
application. It provides the Atlas dashboard shell, Tailwind design tokens, and
the typed shared components in `src/components/`.

## Run locally

From this directory:

```powershell
npm install
npm run dev
```

Run the TypeScript check and production build with `npm run build`. Run the
shared component tests with `npm test`.

## Component library

`src/components/` exports `Button`, `Badge`, `Card`, `MessageBubble`,
`Skeleton`, `Toast`, `Modal`, `EmptyState`, and `Icon`. Components are
presentational; page-level state such as opening the conversation dialog and
submitting the prompt stays in `src/App.tsx`.

The color palette, spacing extensions, font stack, and shadows are defined in
`tailwind.config.js`. Global resets and accessibility defaults live in
`src/styles.css`.
