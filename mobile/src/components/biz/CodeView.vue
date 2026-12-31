<script setup lang="ts">
defineProps<{ code: string }>()
</script>

<template>
  <pre class="codeview">{{ code || '// 暂无代码' }}</pre>
</template>