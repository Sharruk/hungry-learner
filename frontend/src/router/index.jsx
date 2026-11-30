import { createBrowserRouter, Navigate } from 'react-router-dom'
import MainLayout from '../layouts/MainLayout'
import AdminLayout from '../components/admin/AdminLayout'
import ProtectedRoute from '../components/admin/ProtectedRoute'
import { AdminAuthProvider } from '../contexts/AdminAuthContext'

import HomePage from '../pages/HomePage'
import ClassPage from '../pages/ClassPage'
import SubjectPage from '../pages/SubjectPage'
import PaperListPage from '../pages/PaperListPage'
import PaperDetailPage from '../pages/PaperDetailPage'
import OfficialNoticesPage from '../pages/OfficialNoticesPage'
import NoticeDetailPage from '../pages/NoticeDetailPage'
import NewsPage from '../pages/NewsPage'
import NewsDetailPage from '../pages/NewsDetailPage'
import StudyMaterialsPage from '../pages/StudyMaterialsPage'
import StudyMaterialDetailPage from '../pages/StudyMaterialDetailPage'
import SearchPage from '../pages/SearchPage'
import NotFoundPage from '../pages/NotFoundPage'
import SubmitMaterialPage from '../pages/SubmitMaterialPage'
import LeaderboardPage from '../pages/LeaderboardPage'
import CommunityPage from '../pages/CommunityPage'
import CommunityPostDetailPage from '../pages/CommunityPostDetailPage'
import ProfilePage from '../pages/ProfilePage'
import MyContributionsPage from '../pages/MyContributionsPage'
import PrivacyPolicyPage from '../pages/PrivacyPolicyPage'
import TermsOfServicePage from '../pages/TermsOfServicePage'
import DataDeletionPage from '../pages/DataDeletionPage'

import LoginPage from '../pages/admin/LoginPage'
import DashboardPage from '../pages/admin/DashboardPage'
import PapersPage from '../pages/admin/PapersPage'
import AdminOfficialNoticesPage from '../pages/admin/OfficialNoticesPage'
import AdminNewsPage from '../pages/admin/NewsPage'
import ContentStatusPage from '../pages/admin/ContentStatusPage'
import SubmissionsPage from '../pages/admin/SubmissionsPage'
import AdminStudyMaterialsPage from '../pages/admin/StudyMaterialsPage'
import MessagesPage from '../pages/MessagesPage'

const router = createBrowserRouter([
  // ── Public routes ──────────────────────────────────────
  {
    path: '/',
    element: <MainLayout />,
    children: [
      { index: true, element: <HomePage /> },
      { path: 'classes', element: <Navigate to="/#classes" replace /> },
      { path: 'class/:id', element: <ClassPage /> },
      { path: 'subject/:id', element: <SubjectPage /> },
      { path: 'papers', element: <PaperListPage /> },
      { path: 'paper/:id', element: <PaperDetailPage /> },
      { path: 'papers/:id', element: <PaperDetailPage /> },
      { path: 'official-notices', element: <OfficialNoticesPage /> },
      { path: 'notice/:id', element: <NoticeDetailPage /> },
      { path: 'news', element: <NewsPage /> },
      { path: 'news/:slug', element: <NewsDetailPage /> },
      { path: 'study-materials', element: <StudyMaterialsPage /> },
      { path: 'study-materials/:slug', element: <StudyMaterialDetailPage /> },
      { path: 'search', element: <SearchPage /> },
      { path: 'contributors', element: <LeaderboardPage /> },
      { path: 'leaderboard', element: <LeaderboardPage /> },
      { path: 'community', element: <CommunityPage /> },
      { path: 'community/post/:id', element: <CommunityPostDetailPage /> },
      { path: 'submit-material', element: <SubmitMaterialPage /> },
      { path: 'profile', element: <ProfilePage /> },
      { path: 'my-contributions', element: <MyContributionsPage /> },
      { path: 'messages', element: <MessagesPage /> },
      { path: 'privacy-policy', element: <PrivacyPolicyPage /> },
      { path: 'terms-of-service', element: <TermsOfServicePage /> },
      { path: 'data-deletion', element: <DataDeletionPage /> },
      { path: '*', element: <NotFoundPage /> },
    ],
  },

  // ── Admin login (standalone, no layout) ───────────────
  { path: '/admin/login', element: <AdminAuthProvider><LoginPage /></AdminAuthProvider> },

  // ── Protected admin routes (sidebar layout) ───────────
  {
    path: '/admin',
    element: (
      <AdminAuthProvider>
        <ProtectedRoute>
        <AdminLayout />
        </ProtectedRoute>
      </AdminAuthProvider>
    ),
    children: [
      { index: true, element: <Navigate to="/admin/dashboard" replace /> },
      { path: 'dashboard', element: <DashboardPage /> },
      { path: 'users', element: <DashboardPage defaultTab="users" /> },
      { path: 'messages', element: <DashboardPage defaultTab="inbox" /> },
      { path: 'team-chat', element: <DashboardPage defaultTab="team-chat" /> },
      { path: 'papers', element: <PapersPage /> },
      { path: 'study-materials', element: <AdminStudyMaterialsPage /> },
      { path: 'official-notices', element: <AdminOfficialNoticesPage /> },
      { path: 'news', element: <AdminNewsPage /> },
      { path: 'content-status', element: <ContentStatusPage /> },
      { path: 'submissions', element: <SubmissionsPage /> },
      { path: 'roles', element: <DashboardPage defaultTab="roles" /> },
    ],
  },
])

export default router
