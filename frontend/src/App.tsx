import { Routes, Route, Navigate } from "react-router-dom";
import { LoginPage } from "./pages/LoginPage";
import { SignUpPage } from "./pages/SignUpPage";
import { AppPage } from "./pages/AppPage";
import { ChatPanel } from "./features/chat/ChatPanel";
import { RecordsPanel } from "./features/records/RecordsPanel";
import { AuthGuard } from "./auth/AuthGuard";

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/signup" element={<SignUpPage />} />
      <Route
        path="/app"
        element={
          <AuthGuard>
            <AppPage />
          </AuthGuard>
        }
      >
        <Route index element={<Navigate to="chat" replace />} />
        <Route path="chat" element={<ChatPanel />} />
        <Route path="records" element={<RecordsPanel />} />
      </Route>
      <Route path="*" element={<Navigate to="/login" replace />} />
    </Routes>
  );
}
