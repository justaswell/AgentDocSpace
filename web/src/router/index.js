import { createRouter, createWebHistory } from 'vue-router'

const routes = [
  { path: '/login', component: () => import('../views/Login.vue') },
  {
    path: '/',
    component: () => import('../layouts/AdminLayout.vue'),
    redirect: '/dashboard',
    children: [
      { path: 'dashboard', component: () => import('../views/Dashboard.vue'), meta: { title: '工作台' } },
      { path: 'docs', component: () => import('../views/Docs.vue'), meta: { title: '文档管理' } },
      { path: 'qualifications', component: () => import('../views/Qualifications.vue'), meta: { title: '资质库' } },
      { path: 'departments', component: () => import('../views/Departments.vue'), meta: { title: '部门管理' } },
      { path: 'users', component: () => import('../views/Users.vue'), meta: { title: '用户管理' } },
      { path: 'qa', component: () => import('../views/Qa.vue'), meta: { title: 'Q&A 库' } },
      { path: 'audit', component: () => import('../views/Audit.vue'), meta: { title: '审计日志' } },
      { path: 'usage', component: () => import('../views/Usage.vue'), meta: { title: '用量与带宽' } },
      { path: 'settings', component: () => import('../views/Settings.vue'), meta: { title: '系统设置' } },
      { path: 'vendor', component: () => import('../views/Vendor.vue'), meta: { title: '客户实例' } },
    ],
  },
]

const router = createRouter({ history: createWebHistory(), routes })

router.beforeEach((to) => {
  const token = localStorage.getItem('docspace_token')
  if (to.path !== '/login' && !token) return '/login'
  if (to.path === '/login' && token) return '/'
})

export default router
