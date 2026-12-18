import { KeyValuePipe, NgFor } from '@angular/common';
import { Component, OnInit, signal } from '@angular/core';
import { ApiService } from '../services/api.service';

@Component({
  selector: 'app-metrics-page',
  standalone: true,
  imports: [NgFor, KeyValuePipe],
  template: `
    <main class="narrow-page">
      <section class="section-heading">
        <h1>Metrics</h1>
        <p>Product activity, excluding marked test browsers and their uploads and previews.</p>
      </section>
      <div class="metric-grid">
        <article class="metric" *ngFor="let metric of metrics() | keyvalue">
          <span>{{ metric.key }}</span>
          <strong>{{ metric.value }}</strong>
        </article>
      </div>
    </main>
  `
})
export class MetricsPageComponent implements OnInit {
  metrics = signal<Record<string, number>>({});

  constructor(private readonly api: ApiService) {}

  ngOnInit() {
    this.api.metrics().subscribe((metrics) => this.metrics.set(metrics));
  }
}
