/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_URL?: string;
  /** Dev-only: VITE_MOCK_MISSION_STREAM=1 replays a fixture mission stream. */
  readonly VITE_MOCK_MISSION_STREAM?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
