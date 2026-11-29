import RelayAdminSettings from './RelayAdminSettings.mjs'

export default {
    install(ctx) {
        ctx.setSettings({
            relay_admin: {
                component: RelayAdminSettings,
                // Only admins can open /relay-admin, so only show the card to them.
                isVisible: () => ctx.ai.isAdmin,
            },
        })
    },
}
