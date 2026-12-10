<script setup lang="ts">
import AuthView from './components/AuthView.vue'
import ChatWorkspace from './components/ChatWorkspace.vue'
import { useAuth } from './composables/useAuth'

const { isAuthenticated } = useAuth()
</script>

<template>
  <AuthView v-if="!isAuthenticated" />
  <ChatWorkspace v-else />
</template>
