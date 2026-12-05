import { Navigate, Route, Routes } from "react-router-dom";
import AdminLayout from "./layouts/AdminLayout";
import { appRoutes, defaultPath, flattenRoutes } from "./routes/menu";
import { AuthGuard, AuthProvider, LoginPage } from "./auth";
import DshLoginPage from "./pages/DshLogin";

export default function App() {
  const all = flattenRoutes(appRoutes);
  const framed = all.filter((r) => !r.frameless);
  const frameless = all.filter((r) => r.frameless);
  return (
    <AuthProvider>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/dsh-login" element={<DshLoginPage />} />
        <Route element={<AuthGuard />}>
          {frameless.map((route) => (
            <Route key={route.path} path={route.path} element={route.element} />
          ))}
          <Route element={<AdminLayout />}>
            {framed.map((route) => (
              <Route key={route.path} path={route.path} element={route.element} />
            ))}
            <Route path="*" element={<Navigate to={defaultPath} replace />} />
          </Route>
        </Route>
      </Routes>
    </AuthProvider>
  );
}
