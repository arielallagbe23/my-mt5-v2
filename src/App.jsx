import { useState } from 'react'
import { useAuth } from './context/useAuth'
import { AuthPage } from './pages/AuthPage'
import { ResetPasswordPage } from './pages/ResetPasswordPage'
import { HomePage } from './pages/HomePage'
import { ProfilePage } from './pages/ProfilePage'
import { AccountsPage } from './pages/AccountsPage'
import { TasksPage } from './pages/TasksPage'
import { TasksListPage } from './pages/TasksListPage'
import { SetOrderPage } from './pages/SetOrderPage'
import { AccountOrderPage } from './pages/AccountOrderPage'
import { OrdersPage } from './pages/OrdersPage'
import { TrailingStopPage } from './pages/TrailingStopPage'
import { JournalPage } from './pages/JournalPage'
import { MistakesPage } from './pages/MistakesPage'
import { AssigneesPage } from './pages/AssigneesPage'
import { Navbar } from './components/Navbar'
import { SAFE_AREA_SCREEN } from './lib/layout'

function App() {
  const { user, loading } = useAuth()
  const [page, setPage] = useState('home')
  const [editingTaskId, setEditingTaskId] = useState(null)

  // Navigation générique (Navbar, etc.) : repartir sur 'tasks' repart toujours
  // sur une tâche neuve, jamais coincé sur le brouillon précédemment édité.
  function navigate(target) {
    if (target === 'tasks') setEditingTaskId(null)
    setPage(target)
  }

  // Navigation dédiée depuis la liste des tâches : reprendre un brouillon précis.
  function editTask(id) {
    setEditingTaskId(id)
    setPage('tasks')
  }

  if (window.location.pathname === '/reset-password') {
    const token = new URLSearchParams(window.location.search).get('token')
    if (token) return <ResetPasswordPage token={token} />
  }

  if (loading) {
    return (
      <main className={SAFE_AREA_SCREEN}>
        <p className="text-slate-400">Chargement...</p>
      </main>
    )
  }

  if (!user) {
    return <AuthPage />
  }

  return (
    <div className="flex min-h-dvh flex-col bg-black">
      <Navbar page={page} onNavigate={navigate} />
      <main className="flex-1 pt-6 pr-[max(1.25rem,env(safe-area-inset-right))] pb-[max(1.5rem,env(safe-area-inset-bottom))] pl-[max(1.25rem,env(safe-area-inset-left))]">
        {page === 'home' && <HomePage />}
        {page === 'profile' && <ProfilePage />}
        {page === 'accounts' && <AccountsPage />}
        {page === 'tasks' && <TasksPage taskId={editingTaskId} />}
        {page === 'tasksList' && <TasksListPage onEditTask={editTask} />}
        {page === 'setOrder' && <SetOrderPage />}
        {page === 'accountOrder' && <AccountOrderPage />}
        {page === 'orders' && <OrdersPage />}
        {page === 'trailingStop' && <TrailingStopPage />}
        {page === 'journal' && <JournalPage />}
        {page === 'mistakes' && <MistakesPage />}
        {page === 'assignees' && <AssigneesPage />}
      </main>
    </div>
  )
}

export default App
