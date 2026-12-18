import { provideHttpClient, withFetch } from '@angular/common/http';
import { bootstrapApplication } from '@angular/platform-browser';
import { provideRouter } from '@angular/router';
import { AppComponent } from './app/app.component';
import { routes } from './app/app.routes';
import { sanitizeError } from './app/services/analytics.service';
import { watchTestBrowserChanges } from './app/services/test-browser';

watchTestBrowserChanges();

bootstrapApplication(AppComponent, {
  providers: [provideRouter(routes), provideHttpClient(withFetch())]
}).catch((error) => console.error(sanitizeError(error)));
