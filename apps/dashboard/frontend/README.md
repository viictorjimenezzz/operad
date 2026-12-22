# `apps/dashboard/frontend/`

operad Studio: one React 19 + Vite SPA with five rails (Workflows, Runs, Optimize, Benchmarks, Cassettes),
served from `dist/` by the `apps/dashboard` FastAPI backend. All data comes from `/api`; the contract is
`.conductor/foundry-workflows/design/studio-api-wave2.md` and is typed in `src/api.ts`.

```bash
pnpm install --prefer-offline
pnpm dev          # :5173, proxies /api to 127.0.0.1:7860
pnpm typecheck && pnpm lint && pnpm build   # -> dist/
```

Layout: `src/main.tsx` (router + shell), `src/api.ts` (typed client), `src/graph.tsx` (ReactFlow + dagre compound
graph), `src/citations.tsx` (`CitationText`, `EvidenceDrawer`), `src/repair.tsx` (Blame → Fix → Verify),
`src/pages/*` (rails), `src/ui.tsx` (primitives).
