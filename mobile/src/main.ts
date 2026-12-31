import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import router from './router'
import './styles/tokens.css'
import './styles/base.css'
import { useConfigStore } from './stores/config'
import { useAuthStore } from './stores/auth'

const app = createApp(App)
const pinia = createPinia()
app.use(pinia)
app.use(router)

useConfigStore().load()
const auth = useAuthStore()
if (auth.isLoggedIn) auth.fetchMe()

app.mount('#app')