import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { AssistantApp } from "./assistant/AssistantApp";
import "./assistant/assistant.css";

createRoot(document.getElementById("root")!).render(<StrictMode><AssistantApp /></StrictMode>);
