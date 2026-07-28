const gameArea = document.getElementById('game-area');
const startButton = document.getElementById('start-button');
const scoreDisplay = document.getElementById('score');
const sunshineDisplay = document.getElementById('sunshine');
const timerDisplay = document.getElementById('timer');

let score = 0;
let sunshine = 100;
let timer = 60;
let gameInterval;

startButton.addEventListener('click', startGame);

function startGame() {
    score = 0;
    sunshine = 100;
    timer = 60;
    scoreDisplay.innerText = '分数: ' + score;
    sunshineDisplay.innerText = '阳光: ' + sunshine;
    timerDisplay.innerText = '时间: ' + timer;
    gameInterval = setInterval(gameLoop, 1000);
}

function gameLoop() {
    if (timer > 0) {
        timer--;
        timerDisplay.innerText = '时间: ' + timer;
    } else {
        clearInterval(gameInterval);
        alert('游戏结束！你的得分是: ' + score);
    }
}

// 其他游戏逻辑将在此处添加，如植物种植、僵尸行为等。