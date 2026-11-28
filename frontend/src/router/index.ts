import { createRouter, createWebHistory } from 'vue-router'

import CaptureTimeVerify from '@/views/CaptureTimeVerify.vue'
import Overview from '@/views/Overview.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    // 固定路径必须排在 /:moduleKey 前，否则会被动态模块路由抢先匹配。
    { path: '/capture-time', name: 'capture-time', component: CaptureTimeVerify },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
