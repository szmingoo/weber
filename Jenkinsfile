pipeline {
  agent {
    kubernetes {
      inheritFrom 'jenkins-slave'
      defaultContainer 'docker'
      yamlMergeStrategy merge()
      yaml '''
apiVersion: v1
kind: Pod
spec:
  containers:
  - name: docker
    image: hub.designorder.cn/autotest/docker:24.0.7-cli
    command: [sleep]
    args: [99d]
    env:
    - name: DOCKER_TLS_CERTDIR
      value: ""
    volumeMounts:
    - name: docker-socket
      mountPath: /var/run
  - name: docker-daemon
    image: hub.designorder.cn/autotest/docker:24.0.7-dind
    securityContext:
      privileged: true
    env:
    - name: DOCKER_TLS_CERTDIR
      value: ""
    args: [--host=unix:///var/run/docker.sock]
    volumeMounts:
    - name: docker-socket
      mountPath: /var/run
  - name: kubectl
    image: hub.designorder.cn/autotest/kubectl:1.28.8
    command: [sleep]
    args: [99d]
  volumes:
  - name: docker-socket
    emptyDir: {}
'''
    }
  }

  options {
    timestamps()
    disableConcurrentBuilds()
    buildDiscarder(logRotator(numToKeepStr: '20'))
  }

  parameters {
    string(name: 'IMAGE_TAG', defaultValue: 'latest', description: '镜像 tag')
    booleanParam(name: 'DEPLOY', defaultValue: true, description: '构建后部署到 testauto')
  }

  environment {
    REGISTRY = 'hub.designorder.cn'
    BACKEND_IMAGE = "${REGISTRY}/autotest/backend"
    FRONTEND_IMAGE = "${REGISTRY}/autotest/frontend"
    CODE_REVIEW_IMAGE = "${REGISTRY}/autotest/code-review"
    CODE_SCAN_IMAGE = "${REGISTRY}/autotest/code-scan"
    K8S_NAMESPACE = 'testauto'
    PIP_INDEX_URL = 'https://pypi.org/simple'
    NPM_REGISTRY = 'https://registry.npmjs.org/'
  }

  stages {
    stage('Checkout') {
      steps {
        checkout scm
        script { env.GIT_TAG = params.IMAGE_TAG?.trim() ? params.IMAGE_TAG.trim() : 'latest' }
      }
    }

    stage('Build images') {
      parallel {
        stage('backend') {
          steps {
            dir('backend') {
              sh 'docker build --provenance=false --sbom=false --build-arg PIP_INDEX_URL="$PIP_INDEX_URL" -t "$BACKEND_IMAGE:$GIT_TAG" .'
            }
          }
        }
        stage('frontend') {
          steps {
            dir('frontend') {
              sh 'docker build --provenance=false --sbom=false --build-arg NPM_REGISTRY="$NPM_REGISTRY" -t "$FRONTEND_IMAGE:$GIT_TAG" .'
            }
          }
        }
        stage('code review') {
          steps {
            sh 'docker build --provenance=false --sbom=false -t "$CODE_REVIEW_IMAGE:$GIT_TAG" code-review-runner'
          }
        }
        stage('code scan') {
          steps {
            sh 'docker build --provenance=false --sbom=false -f code-review-runner/Dockerfile.scan -t "$CODE_SCAN_IMAGE:$GIT_TAG" code-review-runner'
          }
        }
      }
    }

    stage('Push images') {
      steps {
        withCredentials([usernamePassword(credentialsId: 'nexus-docker', usernameVariable: 'NEXUS_USER', passwordVariable: 'NEXUS_PASS')]) {
          sh '''
            echo "$NEXUS_PASS" | docker login "$REGISTRY" -u "$NEXUS_USER" --password-stdin
            docker push "$BACKEND_IMAGE:$GIT_TAG"
            docker push "$FRONTEND_IMAGE:$GIT_TAG"
            docker push "$CODE_REVIEW_IMAGE:$GIT_TAG"
            docker push "$CODE_SCAN_IMAGE:$GIT_TAG"
          '''
        }
      }
    }

    stage('Deploy') {
      when { expression { return params.DEPLOY == true } }
      steps {
        container('kubectl') {
          withCredentials([file(credentialsId: 'k8s-kubeconfig', variable: 'KUBECONFIG')]) {
            sh '''
              set -eu
              kubectl apply -f k8s/autotest.yaml
              kubectl -n "$K8S_NAMESPACE" set image deploy/autotest-backend backend="$BACKEND_IMAGE:$GIT_TAG"
              for name in worker worker-scheduled worker-prepare worker-small worker-medium worker-large; do
                kubectl -n "$K8S_NAMESPACE" set image "deploy/autotest-$name" worker="$BACKEND_IMAGE:$GIT_TAG"
              done
              kubectl -n "$K8S_NAMESPACE" set image deploy/autotest-beat beat="$BACKEND_IMAGE:$GIT_TAG"
              kubectl -n "$K8S_NAMESPACE" set image deploy/autotest-frontend frontend="$FRONTEND_IMAGE:$GIT_TAG"
              for name in backend worker worker-scheduled worker-prepare worker-small worker-medium worker-large beat frontend; do
                kubectl -n "$K8S_NAMESPACE" rollout restart "deploy/autotest-$name"
              done
              for name in backend worker worker-scheduled worker-prepare worker-small worker-medium worker-large beat frontend; do
                kubectl -n "$K8S_NAMESPACE" rollout status "deploy/autotest-$name" --timeout=300s
              done
            '''
          }
        }
      }
    }
  }

  post {
    always {
      sh 'docker logout "$REGISTRY" || true'
    }
  }
}
