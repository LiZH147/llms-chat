export default {
    template: `
    <div class="mb-8 p-6 rounded-xl shadow-sm" :class="[$styles.card]">
        <h2 class="text-lg font-semibold mb-2" :class="[$styles.heading]">中转站设置</h2>
        <p class="text-sm text-gray-500 dark:text-gray-400 mb-4">
            管理中转站的 Base URL 和 API Key，支持多个中转站。改完立即生效，不用重启服务器。
        </p>
        <a href="/relay-admin" class="inline-block px-4 py-2 text-sm font-medium" :class="[$styles.primaryButton]">
            打开中转站设置
        </a>
    </div>`,
}
