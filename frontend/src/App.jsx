import { lazy, Suspense, useEffect } from 'react';
import { BrowserRouter as Router, Navigate, Route, Routes, useLocation, useNavigationType } from "react-router-dom";
import ProtectedRoute from "./components/ProtectedRoute";
import LoadingScreen from "./components/common/LoadingScreen";
import { Toaster } from "./components/ui/sonner";
import { applyPageMeta, metaForPath } from './lib/pageMeta';
import { ADMIN_ROLES, HIRING_REVIEW_ROLES } from './services/session';

const LandingPage = lazy(() => import("./pages/LandingPage"));
const LoginPage = lazy(() => import("./pages/LoginPage"));
const ForgotPasswordPage = lazy(() => import("./pages/ForgotPasswordPage"));
const ResetPasswordPage = lazy(() => import("./pages/ResetPasswordPage"));
const ApplyPage = lazy(() => import("./pages/ApplyPage"));
const InterviewerDashboardPage = lazy(() => import("./pages/InterviewerDashboardPage"));
const AssessmentPage = lazy(() => import("./pages/AssessmentPage"));
const AdminDashboardPage = lazy(() => import("./pages/AdminDashboardPage"));
const ProctorDashboardPage = lazy(() => import("./pages/ProctorDashboardPage"));
const JobListingsPage = lazy(() => import("./pages/JobListingsPage"));
const NotFoundPage = lazy(() => import("./pages/NotFoundPage"));
const LegalPage = lazy(() => import("./pages/LegalPage"));

// A role's page replaces these with its own once the role has loaded (ApplyPage).
function PageMeta() {
  const { pathname } = useLocation();
  useEffect(() => { applyPageMeta(metaForPath(pathname)); }, [pathname]);
  return null;
}

// A new page opens at its top; the back button keeps the browser's own position.
function ScrollToTop() {
  const { pathname } = useLocation();
  const navigationType = useNavigationType();
  useEffect(() => {
    if (navigationType !== 'POP') window.scrollTo(0, 0);
  }, [navigationType, pathname]);
  return null;
}

function App() {
  return (
    <Router>
      <PageMeta />
      <ScrollToTop />
      <Suspense fallback={<LoadingScreen message="Loading page..." />}>
        <Routes>
            {/* Public routes */}
            <Route path="/" element={<LandingPage />} />
            <Route path="/login" element={<LoginPage />} />
            <Route path="/forgot-password" element={<ForgotPasswordPage />} />
            <Route path="/reset-password" element={<ResetPasswordPage />} />
            <Route path="/jobs" element={<JobListingsPage />} />
            <Route path="/careers" element={<Navigate to="/jobs" replace />} />
            <Route path="/apply" element={<ApplyPage />} />
            <Route path="/apply/:jobId" element={<ApplyPage />} />
            <Route path="/assessment" element={<AssessmentPage />} />
            <Route path="/privacy" element={<LegalPage document="privacy" />} />
            <Route path="/terms" element={<LegalPage document="terms" />} />

            {/* Protected routes — require a valid auth token */}
            <Route path="/dashboard" element={<ProtectedRoute element={<InterviewerDashboardPage />} allowedRoles={HIRING_REVIEW_ROLES} />} />
            <Route path="/interviewer-dashboard" element={<Navigate to="/dashboard" replace />} />
            <Route path="/admin" element={<ProtectedRoute element={<AdminDashboardPage />} allowedRoles={ADMIN_ROLES} />} />
            <Route path="/admin-dashboard" element={<Navigate to="/admin" replace />} />
            <Route path="/proctor" element={<ProtectedRoute element={<ProctorDashboardPage />} allowedRoles={['proctor']} />} />
            <Route path="/proctor-dashboard" element={<Navigate to="/proctor" replace />} />

            <Route path="*" element={<NotFoundPage />} />
        </Routes>
      </Suspense>
      <Toaster closeButton richColors />
    </Router>
  );
}

export default App;
