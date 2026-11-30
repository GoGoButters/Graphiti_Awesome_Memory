import axios from 'axios';

const apiClient = axios.create({
  baseURL: '',
});

// Attach JWT for /admin calls
apiClient.interceptors.request.use((config) => {
  const token = localStorage.getItem('token');
  if (token && config.url?.startsWith('/admin')) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

// Handle 401 from /admin (except login/setup)
apiClient.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error.response?.status;
    const url = error.config?.url || '';
    if (
      status === 401 &&
      url.startsWith('/admin') &&
      !url.includes('/admin/login') &&
      !url.includes('/admin/setup')
    ) {
      localStorage.removeItem('token');
      window.location.href = '/login';
    }
    return Promise.reject(error);
  }
);

export default apiClient;
