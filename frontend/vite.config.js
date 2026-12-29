import {defineConfig} from 'vite';

// Builds the page script into the plugin's static folder under a name that changes
// with its contents, so browsers never reuse an old copy. InvenTree finds the
// current name in .vite/manifest.json.
export default defineConfig({
    base: './',
    build: {
        outDir: '../inventree_batch_actions/static',
        emptyOutDir: true,
        manifest: true,
        rollupOptions: {
            input: ['src/batch_actions.js'],
            // Keep renderBatchActions exported: InvenTree calls it by name.
            preserveEntrySignatures: 'exports-only',
            output: {entryFileNames: 'assets/[name]-[hash].js'},
        },
    },
});
