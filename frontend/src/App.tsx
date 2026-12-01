import { Routes, Route, Navigate } from "react-router";
import { useAuth } from "./auth/AuthContext";
import { LoginPage } from "./pages/LoginPage";
import { SignUpPage } from "./pages/SignUpPage";
import { AppPage } from "./pages/AppPage";
import { ChatPanel } from "./features/chat/ChatPanel";
import { RecordsPanel } from "./features/records/RecordsPanel";

export function App() {
  const { isAuthenticated, patientId } = useAuth();
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/signup" element={<SignUpPage />} />
      <Route path="/app" element={isAuthenticated ? <AppPage key={patientId} /> : <Navigate to="/login" replace />}>
        <Route index element={<Navigate to="chat" replace />} />
        <Route path="chat" element={<ChatPanel />} />
        <Route path="records" element={<RecordsPanel />} />
      </Route>
      <Route path="*" element={<Navigate to="/login" replace />} />
    </Routes>
  );
}
