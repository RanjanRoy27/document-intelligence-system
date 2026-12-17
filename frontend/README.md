# Frontend

The React/Vite interface runs independently from the FastAPI service.

```powershell
npm install
npm run dev
```

By default, Vite proxies `/api` requests to `http://localhost:8000`. Set
`VITE_API_BASE_URL` when the API is served from a different origin.

Run the frontend checks with:

```powershell
npm test
npm run build
npm run lint
```
