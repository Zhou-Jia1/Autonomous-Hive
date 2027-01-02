import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { SecurityApp } from "./security/SecurityApp";
import "./assistant/assistant.css";
import "./security/security.css";
import "./security/workspace-readability.css";

createRoot(document.getElementById("root")!).render(<StrictMode><SecurityApp /></StrictMode>);
