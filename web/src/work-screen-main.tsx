import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { WorkScreen } from "./work-screen/WorkScreen";
import "./work-screen/base.css";
import "./work-screen/screen.css";

createRoot(document.getElementById("root")!).render(<StrictMode><WorkScreen /></StrictMode>);
