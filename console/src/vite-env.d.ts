/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** "mock" (default) or "ws" */
  readonly VITE_HIVE_SOURCE?: string;
  /** wss://host/path of a Hive Protocol v1 endpoint */
  readonly VITE_HIVE_WS_URL?: string;
  /** Comma-separated hosts allowed to receive an auth token */
  readonly VITE_HIVE_TRUSTED_HOSTS?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
