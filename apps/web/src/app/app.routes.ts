import { Routes } from '@angular/router';
import { StudioPageComponent } from './pages/studio.page';
import { TestBrowserPageComponent } from './pages/test-browser.page';

export const routes: Routes = [
  { path: 'test-browser', component: TestBrowserPageComponent },
  { path: '', component: StudioPageComponent },
  { path: 'order-success/:id', loadComponent: () => import('./pages/order-success.page').then(m => m.OrderSuccessPageComponent) },
  { path: 'gallery', loadComponent: () => import('./pages/gallery.page').then(m => m.GalleryPageComponent) },
  { path: 'privacy', loadComponent: () => import('./pages/legal.page').then(m => m.LegalPageComponent), data: { page: 'privacy' } },
  { path: 'terms', loadComponent: () => import('./pages/legal.page').then(m => m.LegalPageComponent), data: { page: 'terms' } },
  { path: 'remake-policy', loadComponent: () => import('./pages/legal.page').then(m => m.LegalPageComponent), data: { page: 'remake' } },
  { path: 'admin/metrics', loadComponent: () => import('./pages/metrics.page').then(m => m.MetricsPageComponent) },
  { path: '**', redirectTo: '' }
];
